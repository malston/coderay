"""Registry of available analyses: name -> module implementing the analysis
interface (NAME, build_flow, add_arguments, init_shared, preview, sent, run)."""
from crawl.analyses import (architecture, backend, git_history, interfaces, product_intent, rules,
                            schema, tour)

ANALYSES = {a.NAME: a for a in (tour, backend, architecture, interfaces, schema, git_history,
                                product_intent, rules)}
