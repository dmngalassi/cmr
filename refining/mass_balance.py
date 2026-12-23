"""Static mass balance of one refinery: config x mode x crude.

Mental model: each unit is a closed mass balance on its feed (t in + H2 = t out).
CDU and VDU yields come from the crude assay and the mode's cut points (fractional
cuts allowed). Other units start from the mode yields, then (REFINERY_HYP.md 2.1):
  - crude correlations: COKER from VR CCR, REF from naphtha N+2A and the RON of the mode,
    FCC from the K factor of the VGO;
  - sulphur rules (KHT, DHT, HC): H2 consumed and H2S made depend on the sulphur of the feed,
    so they are applied while walking the graph, when the feed mix is known;
  - manual overrides in the assay block replace all of the above for that unit.
Volumes are derived at the end (bbl = t / density / 0.158987), so liquid volume is NOT
conserved (that is the processing gain).

Example, HC on Cold Lake VGO (3.49 % S), per 100 t of feed, normal mode:
    H2 in 2.5 + 0.19 x 3.49 = 3.16 | H2S out 1.063 x 3.49 = 3.71 | products 100 + 3.16 - 3.71 = 99.5

Basis: `margin_model.basis_t` tonnes of crude (100 t). Prices are not used here.

Output (rewritten each run, derived from config only):
    data/refining/<config>/<mode>/<crude>/unit_balance.parquet
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

import pandas as pd
import yaml

from utils.paths import get_config_root, get_data_root
from utils.savers import save_formatted_parquet


M3_PER_BBL = 0.158987
BALANCE_COLUMNS = ["unit", "stream", "direction", "wt_pct_feed", "t", "bbl", "density"]
TOL = 1e-6
PNA_DENSITY = {"p": 0.700, "n": 0.775, "a": 0.870}   # typical, to turn N+2A from wt % into vol %
KG_PER_SCF_H2 = 0.00241
MIN_PROP_COVERAGE = 0.7   # a stream property is used if cuts carrying it are >= 70% of its mass


# ----------------------------------------------------------------------------
# config helpers (also used by price_deck.py and margins.py)
# ----------------------------------------------------------------------------
def load_refining_cfg() -> dict:
    with (get_config_root() / "refining.yaml").open(encoding="utf-8") as file:
        return yaml.safe_load(file)


def resolve_mode(mm: dict, mode: str) -> dict:
    """Mode config with inheritance: `inherits: normal` copies the parent, then the
    child's cdu_cuts / vdu_cuts (per stream) and yields (per unit) replace the parent's."""
    cfg = mm["modes"][mode]
    if "inherits" not in cfg:
        return cfg
    parent = resolve_mode(mm, cfg["inherits"])
    merged = {**parent, **{k: v for k, v in cfg.items() if k not in ("inherits", "cdu_cuts", "vdu_cuts", "yields")}}
    for key in ("cdu_cuts", "vdu_cuts", "yields"):
        merged[key] = {**parent.get(key, {}), **cfg.get(key, {})}
    return merged


def output_dir(config: str, mode: str, crude: str) -> Path:
    return get_data_root() / "refining" / config / mode / crude


def bbl(t: float, density: float | None) -> float:
    """Tonnes -> barrels. NaN for streams with no density (gas, coke, H2)."""
    if density is None or pd.isna(density):
        return float("nan")
    return t / density / M3_PER_BBL


# ----------------------------------------------------------------------------
# assay -> CDU / VDU yields
# ----------------------------------------------------------------------------
def _cut_masses(assay: dict) -> dict[str, tuple[float, float]]:
    """cut -> (mass units, density). mass = vol% x density (vol% re-scaled to 100)."""
    cuts = assay["cuts"]
    scale = 100.0 / sum(vol for vol, _ in cuts.values())
    return {cut: (vol * scale * dens, dens) for cut, (vol, dens) in cuts.items()}


def _parse_cuts(cut_list: list) -> list[tuple[str, float]]:
    """Cut list -> [(cut, fraction)]. An item is a cut name (fraction 1) or {cut: fraction}.
    Example: [250-300, 300-350, 350-370, {370-450: 0.25}] = diesel end point ~390 C
    (linear inside the cut, same density as the whole cut)."""
    parsed = []
    for item in cut_list:
        if isinstance(item, dict):
            parsed.extend((str(c), float(f)) for c, f in item.items())
        else:
            parsed.append((str(item), 1.0))
    return parsed


def _cut_shares(stream_cuts: dict) -> dict[str, float]:
    """Total fraction of each cut used by a group of streams."""
    shares = defaultdict(float)
    for cut_list in stream_cuts.values():
        for cut, frac in _parse_cuts(cut_list):
            shares[cut] += frac
    return shares


def _blend(masses: dict, cut_list: list) -> tuple[float, float]:
    """(mass, density) of a stream made of (fractions of) cuts. density = sum mass / sum vol."""
    parts = _parse_cuts(cut_list)
    missing = [c for c, _ in parts if c not in masses]
    if missing:
        raise KeyError(f"Cuts {missing} are not in the assay.")
    mass = sum(masses[c][0] * f for c, f in parts)
    vol = sum(masses[c][0] * f / masses[c][1] for c, f in parts)
    return mass, mass / vol


def _stream_props(assay: dict, masses: dict, stream_cuts: dict) -> dict[str, dict]:
    """Mass-weighted cut properties per stream, e.g. {"vr": {"ccr": 2.4}, "hsr": {"n2a": 68}}.
    Uses the cuts that carry the property if they cover >= 70% of the stream mass
    (e.g. max-gasoline naphtha includes half of 150-200, which has no PNA).
    N+2A is built from n and a when both are given: n2a in wt %, n2a_vol in volume % (typical
    densities of PNA_DENSITY), pna_density = density of the cuts that carry n and a."""
    cut_props = assay.get("cut_props", {})
    out = {}
    for stream, cut_list in stream_cuts.items():
        parts = _parse_cuts(cut_list)
        names = {k for c, _ in parts for k in cut_props.get(c, {})}
        props = {}
        total = sum(masses[c][0] * f for c, f in parts)
        for name in names:
            have = [(c, f) for c, f in parts if name in cut_props.get(c, {})]
            w = sum(masses[c][0] * f for c, f in have)
            if w >= MIN_PROP_COVERAGE * total:   # cuts with the property cover enough of the stream
                props[name] = sum(masses[c][0] * f * cut_props[c][name] for c, f in have) / w
        if "n" in props and "a" in props:
            props["n2a"] = props["n"] + 2 * props["a"]
            vol = {"n": props["n"] / PNA_DENSITY["n"], "a": props["a"] / PNA_DENSITY["a"],
                   "p": (100 - props["n"] - props["a"]) / PNA_DENSITY["p"]}
            props["n2a_vol"] = 100 * (vol["n"] + 2 * vol["a"]) / sum(vol.values())
            pna = [item for item in cut_list if "n" in cut_props.get(_parse_cuts([item])[0][0], {})]
            props["pna_density"] = _blend(masses, pna)[1]
        out[stream] = props
    return out


def assay_yields(assay: dict, mode_cfg: dict) -> tuple[dict, dict, dict, dict]:
    """Return (cdu_out wt%, vdu_out wt%, densities, stream properties) from assay + cut points."""
    masses = _cut_masses(assay)
    cdu_shares = _cut_shares(mode_cfg["cdu_cuts"])
    bad = {c: round(f, 4) for c, f in cdu_shares.items() if abs(f - 1.0) > TOL}
    if sorted(cdu_shares) != sorted(masses) or bad:
        raise ValueError(f"cdu_cuts must use every assay cut exactly 100%. Problems: {bad or sorted(cdu_shares)}")

    total = sum(m for m, _ in masses.values())
    densities, cdu_out = {}, {}
    for stream, cut_list in mode_cfg["cdu_cuts"].items():
        mass, dens = _blend(masses, cut_list)
        cdu_out[stream] = 100.0 * mass / total
        densities[stream] = dens

    ar_shares = _cut_shares({"ar": mode_cfg["cdu_cuts"]["ar"]})
    vdu_shares = _cut_shares(mode_cfg["vdu_cuts"])
    if set(ar_shares) != set(vdu_shares) or any(abs(ar_shares[c] - vdu_shares[c]) > TOL for c in ar_shares):
        raise ValueError(f"vdu_cuts must split exactly the AR cuts {dict(ar_shares)}. Used: {dict(vdu_shares)}")

    ar_mass, _ = _blend(masses, mode_cfg["cdu_cuts"]["ar"])
    fg = mode_cfg.get("vdu_fuel_gas_wt", 0.0)
    vdu_out = {"fuel_gas": fg}
    for stream, cut_list in mode_cfg["vdu_cuts"].items():
        mass, dens = _blend(masses, cut_list)
        vdu_out[stream] = (100.0 - fg) * mass / ar_mass
        densities[stream] = dens

    props = _stream_props(assay, masses, {**mode_cfg["cdu_cuts"], **mode_cfg["vdu_cuts"]})
    return cdu_out, vdu_out, densities, props


# ----------------------------------------------------------------------------
# crude effect: correlations on assay properties
# ----------------------------------------------------------------------------
def _coker_yields(base: dict, corr: dict, props: dict, mode_cfg: dict) -> dict:
    """Gary & Handwerk delayed coker: coke = 1.6 CCR, C4- gas = 7.8 + 0.144 CCR,
    naphtha = 11.29 + 0.343 CCR, gasoil = rest. Coefficients in yaml."""
    ccr = props["ccr"]
    coke = corr["coke"][0] + corr["coke"][1] * ccr
    gas = corr["gas"][0] + corr["gas"][1] * ccr
    naphtha = corr["naphtha"][0] + corr["naphtha"][1] * ccr
    split = corr["gas_split"]
    out = {
        "petcoke": coke,
        "fuel_gas": gas * split["fuel_gas"],
        "lpg": gas * split["lpg"],
        "coker_naphtha": naphtha,
        "coker_gasoil": 100.0 - coke - gas - naphtha,
    }
    return {"h2_wt": base.get("h2_wt", 0.0), "out": out}


def _reformer_yields(base: dict, corr: dict, props: dict, mode_cfg: dict) -> dict:
    """Reformate vol % = a + b x RON + c x N+2A (vol %), then to wt % with the densities.
    H2 = mode H2 + h2_slope x (N+2A in wt % - reference). LPG + fuel gas = rest, at the base ratio.
    WTI, RON 96: 142.79 - 0.770 x 96 + 0.219 x 63.9 = 82.8 vol % x 0.795 / 0.744 = 88.5 wt %."""
    intercept, ron_slope, n2a_slope = corr["reformate_vol"]
    vol = intercept + ron_slope * mode_cfg["reformer_ron"] + n2a_slope * props["n2a_vol"]
    reformate = vol * corr["reformate_density"] / props["pna_density"]
    hydrogen = max(base["out"]["hydrogen"] + corr["h2_slope"] * (props["n2a"] - corr["n2a_ref"]), 0.0)
    light = base["out"]["lpg"] + base["out"]["fuel_gas"]
    rest = 100.0 - reformate - hydrogen
    out = {"reformate": reformate, "hydrogen": hydrogen,
           "lpg": rest * base["out"]["lpg"] / light, "fuel_gas": rest * base["out"]["fuel_gas"] / light}
    return {"h2_wt": 0.0, "out": out}


def _fcc_yields(base: dict, corr: dict, props: dict, mode_cfg: dict) -> dict:
    """Conversion (100 - LCO - slurry) moves with the K factor of the VGO. Coke is fixed, the other
    converted products and LCO + slurry change in proportion.
    Mars, normal: 77 + 17.3 x (11.74 - 12.46) = 64.5 -> gasoline 52 x (64.5 - 5.5) / (77 - 5.5) = 42.9."""
    out = base["out"]
    heavy = [s for s in ("lco", "slurry") if s in out]
    conversion = 100.0 - sum(out[s] for s in heavy)
    new = conversion + corr["conversion_slope"] * (props["k"] - corr["k_ref"])
    light_factor = (new - out["fcc_coke"]) / (conversion - out["fcc_coke"])
    heavy_factor = (100.0 - new) / (100.0 - conversion)
    factors = {s: heavy_factor if s in heavy else 1.0 if s == "fcc_coke" else light_factor for s in out}
    return {"h2_wt": base.get("h2_wt", 0.0), "out": {s: w * factors[s] for s, w in out.items()}}


def _k_factor(assay: dict, boiling_c: dict) -> float:
    """Watson K = (boiling point in Rankine)^(1/3) / density of a group of cuts.
    boiling_c: cut -> middle of the cut in C, weighted here by volume."""
    cuts = assay["cuts"]
    vol = sum(cuts[c][0] for c in boiling_c)
    celsius = sum(cuts[c][0] * t for c, t in boiling_c.items()) / vol
    density = sum(cuts[c][0] * cuts[c][1] for c in boiling_c) / vol
    return ((celsius + 273.15) * 1.8) ** (1 / 3) / density


# unit -> (function, properties it needs from the feed stream)
CORRELATIONS = {
    "COKER": (_coker_yields, ["ccr"]),
    "REF": (_reformer_yields, ["n2a", "n2a_vol", "pna_density"]),
    "FCC": (_fcc_yields, ["k"]),
}


def _apply_crude_effect(specs: dict, mm: dict, props: dict, crude: str, mode_cfg: dict) -> dict:
    """mode base -> correlations (if the assay has the properties) -> manual crude overrides."""
    for unit, corr in mm.get("correlations", {}).items():
        if unit not in specs:
            continue
        function, names = CORRELATIONS[unit]
        feed_props = dict(props.get(corr["feed_stream"], {}))
        if "k_boiling_c" in corr:
            feed_props["k"] = _k_factor(mm["assays"][crude], corr["k_boiling_c"])
        missing = [n for n in names if n not in feed_props]
        if missing:
            print(f"  WARNING {unit}: {missing} of '{corr['feed_stream']}' not in assay "
                  f"'{crude}', using mode yields.")
            continue
        specs[unit] = function(specs[unit], corr, feed_props, mode_cfg)
        print(f"  {unit}: yields from {corr['feed_stream']} "
              + ", ".join(f"{n} = {feed_props[n]:.2f}" for n in names))

    for unit, spec in mm["assays"][crude].get("yields", {}).items():
        specs[unit] = {**spec, "manual": True}
        print(f"  {unit}: manual override for {crude}")
    return specs


# ----------------------------------------------------------------------------
# sulphur: H2 consumed and H2S made by the hydrotreaters and the hydrocracker
# ----------------------------------------------------------------------------
def _h2_consumption(rule: dict, s_wt: float, density: float) -> float:
    """H2 in wt % of one feed stream. Two kinds of rule:
    wt  : [intercept, slope on S %]
    scf : [intercept, slope on S %, slope on % of sulphur removed], scf per bbl, down to product_ppm."""
    if "wt" in rule:
        return rule["wt"][0] + rule["wt"][1] * s_wt
    removed = max(100.0 * (1 - rule["product_ppm"] / 1e4 / s_wt), 0.0)
    scf_bbl = rule["scf"][0] + rule["scf"][1] * s_wt + rule["scf"][2] * removed
    return max(100.0 * scf_bbl * KG_PER_SCF_H2 / (density * M3_PER_BBL * 1000), 0.0)


def _apply_sulphur(unit: str, spec: dict, feed: dict, rules: dict, props: dict, densities: dict) -> dict:
    """H2 by sulphur, then products = 100 + H2 - H2S, scaled in proportion. H2S is a stream with no value."""
    unit_rules = rules["units"].get(unit)
    if unit_rules is None or spec.get("manual"):
        return spec
    total = sum(feed.values())
    h2 = h2s = 0.0
    for stream, t in feed.items():
        s_wt = props.get(rules["same_as"].get(stream, stream), {}).get("s")
        if s_wt is None:
            raise KeyError(f"{unit}: no sulphur for feed '{stream}' in the assay (see sulphur.same_as).")
        rule = unit_rules.get(stream, unit_rules.get("all"))
        if rule is None:
            raise KeyError(f"{unit}: no H2 rule for feed '{stream}' in margin_model.sulphur.")
        extra = spec["h2_wt"] if rule.get("add_mode_h2") else 0.0
        h2 += t / total * (extra + _h2_consumption(rule, s_wt, densities[stream]))
        h2s += t / total * rules["h2s_per_s"] * s_wt
    scale = (100.0 + h2 - h2s) / sum(spec["out"].values())
    print(f"  {unit}: H2 {h2:.2f}, H2S {h2s:.2f}, products {100 + h2 - h2s:.1f} wt% of feed")
    return {"h2_wt": h2, "out": {**{s: w * scale for s, w in spec["out"].items()}, "h2s": h2s}}


# ----------------------------------------------------------------------------
# graph walk
# ----------------------------------------------------------------------------
def _unit_specs(mm: dict, config: str, mode: str, crude: str) -> tuple[dict, dict, dict]:
    """unit -> {"h2_wt": x, "out": {stream: wt%}} for the units of the config,
    plus densities and stream properties."""
    mode_cfg = resolve_mode(mm, mode)
    assay = mm["assays"][crude]
    cdu_out, vdu_out, assay_dens, props = assay_yields(assay, mode_cfg)

    specs = {"CDU": {"h2_wt": 0.0, "out": cdu_out}, "VDU": {"h2_wt": 0.0, "out": vdu_out}}
    specs.update({u: dict(s) for u, s in mode_cfg["yields"].items()})
    units = mm["configs"][config]["units"]
    missing = [u for u in units if u not in specs]
    if missing:
        raise KeyError(f"No yields in mode '{mode}' for units {missing}.")
    specs = _apply_crude_effect({u: specs[u] for u in units}, mm, props, crude, mode_cfg)

    for unit in units:
        spec = specs[unit]
        total_out = sum(spec["out"].values())
        if abs(total_out - (100.0 + spec.get("h2_wt", 0.0))) > 1e-4:
            raise ValueError(
                f"{unit}: outputs sum to {total_out:.4f} wt%, expected 100 + h2_wt "
                f"= {100 + spec.get('h2_wt', 0.0):.4f}."
            )
        negative = {s: w for s, w in spec["out"].items() if w < 0}
        if negative:
            raise ValueError(f"{unit}: negative yields {negative} for crude '{crude}'.")

    # Priority: assay cuts < generic yaml densities < crude-specific densities.
    # One density per stream, so bbl and USD/t are consistent across units.
    densities = {**assay_dens, **mm.get("densities", {}), **assay.get("densities", {})}
    densities["crude"] = assay["crude_density"]
    return specs, densities, props


def _process_order(specs: dict, routing: dict) -> list[str]:
    """Topological order: a unit runs after every unit that makes one of its feeds."""
    feeds = defaultdict(set)
    for stream, dests in routing.items():
        for unit in dests:
            if unit not in specs:
                raise KeyError(f"Routing sends '{stream}' to '{unit}', which is not in the config.")
            feeds[unit].add(stream)

    producers = defaultdict(set)
    for unit, spec in specs.items():
        for stream in spec["out"]:
            producers[stream].add(unit)

    deps = {u: {p for s in feeds[u] for p in producers[s]} - {u} for u in specs}
    order, done = [], set()
    while len(order) < len(specs):
        ready = [u for u in specs if u not in done and deps[u] <= done]
        if not ready:
            raise ValueError(f"Routing has a loop among {sorted(set(specs) - done)}.")
        for unit in ready:
            order.append(unit)
            done.add(unit)
    return order


def build_unit_balance(cfg: dict, config: str, mode: str, crude: str) -> pd.DataFrame:
    """Walk the graph and return one row per (unit, stream, direction)."""
    mm = cfg["margin_model"]
    specs, densities, props = _unit_specs(mm, config, mode, crude)
    routing = mm["configs"][config]["routing"]

    for stream, dests in routing.items():
        share = sum(dests.values())
        if share > 1.0 + TOL:
            raise ValueError(f"'{stream}' is routed {share:.3f} > 100%.")

    produced = defaultdict(float, {"crude": float(mm["basis_t"])})
    rows = []
    for unit in _process_order(specs, routing):
        feed = {
            s: produced[s] * dests[unit]
            for s, dests in routing.items()
            if unit in dests and produced[s] > 0
        }
        feed_t = sum(feed.values())
        if feed_t <= 0:
            print(f"  WARNING {unit}: no feed, skipped.")
            continue
        spec = _apply_sulphur(unit, specs[unit], feed, mm["sulphur"], props, densities)

        h2_in = feed_t * spec.get("h2_wt", 0.0) / 100.0
        inputs = dict(feed, **({"hydrogen": h2_in} if h2_in > 0 else {}))
        outputs = {s: feed_t * w / 100.0 for s, w in spec["out"].items()}

        if abs(sum(inputs.values()) - sum(outputs.values())) > TOL:
            raise ValueError(f"{unit}: mass balance does not close.")

        for direction, flows in (("in", inputs), ("out", outputs)):
            for stream, t in flows.items():
                dens = densities.get(stream)
                rows.append(
                    {
                        "unit": unit,
                        "stream": stream,
                        "direction": direction,
                        "wt_pct_feed": 100.0 * t / feed_t,
                        "t": t,
                        "bbl": bbl(t, dens),
                        "density": dens if dens is not None else float("nan"),
                    }
                )
        for stream, t in outputs.items():
            produced[stream] += t

    return pd.DataFrame(rows, columns=BALANCE_COLUMNS)


def _print_summary(balance: pd.DataFrame, basis_t: float) -> None:
    """Final slate = what the refinery makes and does not route on (net of all units)."""
    signed = balance.assign(net=balance["t"].where(balance["direction"] == "out", -balance["t"]))
    net = signed.groupby("stream")["net"].sum()
    net = net[net.abs() > TOL]
    dens = balance.groupby("stream")["density"].first()
    liquids = net[(net > 0) & dens.reindex(net.index).notna()]
    crude_bbl = bbl(basis_t, dens["crude"])
    liq_bbl = sum(bbl(t, dens[s]) for s, t in liquids.items())

    print(f"  crude {basis_t:.1f} t = {crude_bbl:.1f} bbl ; liquid products {liq_bbl:.1f} bbl "
          f"({liq_bbl - crude_bbl:+.1f}) ; mass check {net.sum():+.6f} t")
    for stream, t in net.sort_values(ascending=False).items():
        print(f"    {stream:18s} {t:8.3f} t")


def run_mass_balance(config: str | None = None, mode: str | None = None,
                     crude: str | None = None) -> pd.DataFrame:
    """Build and save the static unit balance for config x mode x crude."""
    cfg = load_refining_cfg()
    mm = cfg["margin_model"]
    config = config or mm["run"]["config"]
    mode = mode or mm["run"]["mode"]
    crude = crude or mm["run"]["crude"]

    print(f"Mass balance: {config} / {mode} / {crude}")
    balance = build_unit_balance(cfg, config, mode, crude)
    _print_summary(balance, mm["basis_t"])

    path = output_dir(config, mode, crude) / "unit_balance.parquet"
    out = balance.copy()
    for col in ["wt_pct_feed", "t", "bbl", "density"]:
        out[col] = out[col].round(6)
    save_formatted_parquet(out, path, BALANCE_COLUMNS)
    print(f"  {len(out)} rows -> {path}")
    return balance


if __name__ == "__main__":
    run_mass_balance()
