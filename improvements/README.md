# improvements/

Backlog and decision log for the CMR models (refinery margin engine first).

| File | What goes in it |
|---|---|
| `BACKLOG.md` | Open items. One row per item, with an id, priority and status. |
| `LOG.md` | Dated log of decisions and what changed. Newest first. |
| `IMP-xxx_<topic>.md` | Optional design note for a big item (method, sources, examples). |

Rules
- Ids never change (IMP-001, IMP-002, ...). A closed item stays in the table with status `done` or `dropped`.
- Priority: P1 = blocks trading use, P2 = changes the signal, P3 = realism or nice to have.
- Status: `open`, `discussing`, `in progress`, `done`, `dropped`.
- Every model change that closes an item gets a line in `LOG.md` and, if relevant, a note in the next report version.
