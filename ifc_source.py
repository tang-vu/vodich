"""Inspect a project IFC and optionally measure a page of products in model coordinates."""

import json
import sys
from collections import Counter
from itertools import islice

import ifcopenshell
import ifcopenshell.geom
from ifcopenshell.util.shape import get_vertices


def describe(path, query, start, bounds):
    model = ifcopenshell.open(path)
    products = sorted(model.by_type("IfcProduct"), key=lambda item: item.id())
    counts = Counter(p.is_a() for p in products)
    needle = query.strip().casefold()

    def matches(product):
        if needle.startswith("#") and needle[1:].isdecimal():
            return product.id() == int(needle[1:])
        labels = (product.is_a(), product.Name, product.GlobalId, getattr(product, "Tag", None))
        return any(needle in str(value or "").casefold() for value in labels)

    limit = 8 if bounds else 30
    matching = (p for p in products if matches(p))
    page = list(islice(matching, start - 1, start + limit))
    response = {
        "schema": model.schema, "product_counts": dict(sorted(counts.items())),
        "products": [], "next_start": start + limit if len(page) > limit else None,
    }
    if bounds:
        settings = ifcopenshell.geom.settings()
        settings.set("use-world-coords", True)
        settings.set("convert-back-units", False)
        response["bounds_frame"] = "Axis-aligned XYZ in project world coordinates, metres, before map conversion"
    for product in page[:limit]:
        item = {
            "step": f"#{product.id()}", "type": product.is_a(), "guid": product.GlobalId,
            "name": (product.Name or "")[:200], "tag": (getattr(product, "Tag", None) or "")[:100],
        }
        if bounds:
            if product.Representation is None:
                item["geometry_issue"] = "no product representation"
            else:
                try:
                    shape = ifcopenshell.geom.create_shape(settings, product)
                    vertices = get_vertices(shape.geometry)
                    # Keep the native shape alive while reading its vertex buffer.
                    item["min_m"] = vertices.min(axis=0).tolist()
                    item["max_m"] = vertices.max(axis=0).tolist()
                except (RuntimeError, ValueError) as exc:
                    item["geometry_issue"] = str(exc)[:240]
        response["products"].append(item)
    return response


if __name__ == "__main__":
    try:
        report = describe(sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4] == "1")
        print(json.dumps(report, allow_nan=False, ensure_ascii=False))
    except (OSError, RuntimeError, ValueError) as exc:
        sys.exit(str(exc)[:400])
