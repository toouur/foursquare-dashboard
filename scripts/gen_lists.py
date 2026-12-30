# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""gen_lists.py — Generate lists.html from lists.json."""
import json
from pathlib import Path


def build_page(
    csv_path: str,
    config_dir: str,
    out_path: str,
    tmpl_path: str,
    lists_data_json: str,
    country_count: int = 0,
    extra: dict | None = None,
) -> None:
    tmpl = Path(tmpl_path).read_text(encoding="utf-8")
    html = tmpl.replace("LISTS_DATA_PLACEHOLDER", lists_data_json)
    # almost finished lists + saved places in the city of the newest check-in (metrics.pages)
    html = html.replace("LISTS_EXTRA_PLACEHOLDER", json.dumps(extra or {}, ensure_ascii=False).replace("</", "<\\/"))
    html = html.replace("{{ACROSS_COUNTRIES}}", f" across {country_count} countries" if country_count else "")
    Path(out_path).write_text(html, encoding="utf-8")
    size = Path(out_path).stat().st_size // 1024
    print(f"lists.html -> {out_path}  ({size}KB)")
