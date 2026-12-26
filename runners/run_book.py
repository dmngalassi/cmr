"""Run portfolio books: simulate each variant, then compare them (strategies/book.py, config/book.yaml).

Needs the lines' backtests on disk first (python -m runners.run_strategies).
Edit BOOKS_TO_RUN to choose what runs, then (repo root):
    python -m runners.run_book
From code:
    run_books("survivors_v0")                        # every variant + comparison table
    run_books("survivors_v0", variants=["util50"])   # one variant
    run_books(save=False, compare=False)             # dry run: print reports, write nothing
"""

from time import perf_counter

from strategies.book import book_variants, compare_books, run_book


# Books run by default (names = blocks under `books:` in config/book.yaml), every variant each.
BOOKS_TO_RUN = []  # empty since the clean restart (26-12-2026)


def run_books(
    books: str | list[str] | None = None,
    variants: list[str] | None = None,
    source: str = "eia_historical",
    save: bool = True,
    compare: bool = True,
):
    """Run run_book for each book x variant, then compare_books per book.

    books:    one name, a list, or None -> BOOKS_TO_RUN.
    variants: subset of variants (only with a single book), or None -> all variants
              in config/book.yaml (a book without variants runs once with its base params).
    save:     write the book tables to data/sst/<source>/_book/<book>/<variant>/ (overwrites).
    compare:  print the side-by-side table; reads the saved tables, so it needs save=True.
    """
    start_time = perf_counter()
    if books is None:
        books = BOOKS_TO_RUN
    elif isinstance(books, str):
        books = [books]
    if variants is not None and len(books) != 1:
        raise ValueError("variants needs exactly one book.")

    try:
        for book in books:
            book_vars = variants if variants is not None else book_variants(book)
            for variant in book_vars or [None]:
                label = f"{book}/{variant}" if variant else book
                print(f"Running book {label} on {source}...")
                print("-------------------------------------------------")
                run_book(book, variant, source=source, save=save)
                print("-------------------------------------------------")
            if compare and save and book_vars:
                compare_books(book, list(book_vars), source=source)
                print("=================================================")
    finally:
        print(f"Total time: {perf_counter() - start_time:.2f} seconds.")


if __name__ == "__main__":
    run_books()
