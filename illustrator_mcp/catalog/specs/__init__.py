"""Catalog entries, one module per category. Importing this package registers them all."""
from illustrator_mcp.catalog.specs import (  # noqa: F401
    app_documents, artboards_layers, shapes_items, text, color_style, effects_paths,
    symbols_images, export_data, automation, inspect,
)
