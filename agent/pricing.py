"""Fetch the price of the triage model from the AWS Price List API and store it with its dates.

The Price List API is the machine-readable form of the public Bedrock price page
(https://aws.amazon.com/bedrock/pricing/). `publication_date` is the date of the price,
`fetched_at` is when it was read. The result goes to pricing.json next to this file, which the
evaluation uses for cost per case. Needs a profile that may call pricing:GetProducts
(the read-only "default" profile can; rl-triage cannot, on purpose).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
PRICING_FILE = HERE / "pricing.json"
PRICE_PAGE = "https://aws.amazon.com/bedrock/pricing/"
PRICE_LIST_ENDPOINT_REGION = "us-east-1"  # the Price List API is served from a few regions only

FEATURES = {"On-demand Inference": "on_demand", "Batch Inference": "batch"}


def _slug(text: str) -> str:
    """'Prompt cache read input tokens' -> 'cache_read_input' style keys."""
    s = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    s = s.removesuffix("_tokens").removeprefix("prompt_")
    return s


def fetch_products(session, region_code: str, price_list_model: str) -> list[dict]:
    client = session.client("pricing", region_name=PRICE_LIST_ENDPOINT_REGION)
    filters = [
        {"Type": "TERM_MATCH", "Field": "regionCode", "Value": region_code},
        {"Type": "TERM_MATCH", "Field": "model", "Value": price_list_model},
    ]
    products: list[dict] = []
    for page in client.get_paginator("get_products").paginate(
        ServiceCode="AmazonBedrock", Filters=filters, FormatVersion="aws_v1"
    ):
        products.extend(json.loads(item) for item in page["PriceList"])
    return products


def parse_products(products: list[dict]) -> dict:
    """Turn Price List products into {feature: {kind: price string}} and check what we rely on."""
    prices: dict[str, dict[str, str]] = {}
    usage_types: dict[str, str] = {}
    publication_dates: set[str] = set()
    for product in products:
        attrs = product["product"]["attributes"]
        feature = FEATURES.get(attrs.get("feature", ""), _slug(attrs.get("feature", "other")))
        kind = _slug(attrs.get("inferenceType", "unknown"))
        publication_dates.add(product.get("publicationDate", ""))
        for term in product["terms"].get("OnDemand", {}).values():
            for dim in term["priceDimensions"].values():
                if dim["unit"] != "1K tokens":
                    raise ValueError(f"unexpected unit {dim['unit']!r} for {attrs.get('usagetype')}")
                key = f"{feature}.{kind}"
                if key in usage_types:
                    raise ValueError(f"two prices for {key}: {usage_types[key]} and {attrs.get('usagetype')}")
                prices.setdefault(feature, {})[kind] = dim["pricePerUnit"]["USD"]
                usage_types[key] = attrs.get("usagetype", "")
    for needed in ("input", "output"):
        if needed not in prices.get("on_demand", {}):
            raise ValueError(f"no on-demand {needed} token price found; got {sorted(usage_types)}")
    return {
        "prices": prices,
        "usage_types": usage_types,
        "publication_date": max(publication_dates),
    }


def cost_usd(pricing: dict, input_tokens: int, output_tokens: int) -> Decimal:
    """On-demand cost of one call, from a loaded pricing.json."""
    per_1k = pricing["usd_per_1k_tokens"]["on_demand"]
    return (Decimal(per_1k["input"]) * input_tokens + Decimal(per_1k["output"]) * output_tokens) / 1000


def load(path: Path = PRICING_FILE) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--profile", default="default", help="AWS CLI profile (default: %(default)s)")
    parser.add_argument("--region", default="eu-north-1", help="region of the model (default: %(default)s)")
    parser.add_argument("--model-id", default="amazon.nova-lite-v1:0")
    parser.add_argument("--price-list-model", default="Nova Lite", help="'model' attribute in the Price List")
    parser.add_argument("--out", type=Path, default=PRICING_FILE)
    args = parser.parse_args(argv)

    import boto3  # imported here so that cost_usd() and load() work without boto3 (CI replay)

    session = boto3.Session(profile_name=args.profile)
    products = fetch_products(session, args.region, args.price_list_model)
    if not products:
        print(f"no Price List products for {args.price_list_model!r} in {args.region}", file=sys.stderr)
        return 1
    parsed = parse_products(products)
    result = {
        "model_id": args.model_id,
        "price_list_model": args.price_list_model,
        "region": args.region,
        "currency": "USD",
        "usd_per_1k_tokens": parsed["prices"],
        "usage_types": parsed["usage_types"],
        "source": {
            "api": "AWS Price List API, GetProducts, ServiceCode=AmazonBedrock",
            "page": PRICE_PAGE,
            "publication_date": parsed["publication_date"],
            "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
    }
    args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    on_demand = parsed["prices"]["on_demand"]
    print(f"{args.price_list_model} in {args.region}, on-demand, USD per 1K tokens: "
          f"input {on_demand['input']}, output {on_demand['output']} "
          f"(published {parsed['publication_date']}) -> {args.out.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
