# Copyright 2026 Andrei Patsiomkin
# SPDX-License-Identifier: Apache-2.0

"""gen_shouts.py — Generate shouts.html (all shout-bearing check-ins)."""
import json
from pathlib import Path

from metrics.localtime import local_dt


def build_page(
    csv_path: str,
    config_dir: str,
    out_path: str,
    tmpl_path: str,
    shouts: list | None = None,
    country_count: int = 0,
    swarm_user_id: str = "",
    **_extra,
) -> None:
    tmpl = Path(tmpl_path).read_text(encoding="utf-8")
    shouts = shouts or []

    # Format display date once at build time so the client doesn't have to
    # construct a Date() per record.
    out: list[dict] = []
    for s in shouts:
        ts = s["ts"]
        try:
            date_str = local_dt(ts, s.get("lat"), s.get("lng"), s.get("country")).strftime("%d %b %Y")
        except (ValueError, OSError):
            date_str = ""
        out.append({
            "ts":         ts,
            "date":       date_str,
            "text":       s["text"],
            "venue":      s.get("venue", ""),
            "venue_id":   s.get("venue_id", ""),
            "city":       s.get("city", ""),
            "country":    s.get("country", ""),
            "category":   s.get("category", ""),
            "companions": s.get("companions", []),
            "checkin_id": s.get("checkin_id", ""),
            "comments":   s.get("comments", []),
        })

    n_text = sum(1 for s in out if s["text"])
    n_countries = len({s["country"] for s in out if s["text"] and s["country"]})
    data_json = json.dumps(out, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html = (
        tmpl
        .replace("SHOUTS_DATA_PLACEHOLDER", data_json)
        .replace("{{COUNTRIES}}", str(n_countries or country_count))
        .replace("{{SHOUTS_TOTAL}}", f"{n_text:,}")
        .replace("{{SWARM_USER_ID}}", swarm_user_id or "")
    )
    Path(out_path).write_text(html, encoding="utf-8")
    size = Path(out_path).stat().st_size // 1024
    print(f"shouts.html -> {out_path}  ({size}KB, {len(out):,} shouts)")
