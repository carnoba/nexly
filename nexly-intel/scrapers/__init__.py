"""Source scrapers that ingest fresh leads into ``intel.db``.

Each scraper exposes a ``scrape_to_db(...)`` that upserts normalized posts into
``intel_posts`` so the scorer can process them.
"""