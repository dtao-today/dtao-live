"""The private status page: one HTML file and one JSON file on the host, never uploaded. No address, key or token is ever in it."""
from __future__ import annotations

import html
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import disks, past
from .pgsource import UNREAD_MAX
from .redact import clean_doc
from .settings import most_uploads

if TYPE_CHECKING:
    from .service import Service


def backup_age_h(folder: str, now: float) -> float | None:
    """hours since the last complete backup (whoever makes backups touches LAST_OK in backup_dir); None = none yet"""
    try:
        return (now - (Path(folder) / "LAST_OK").stat().st_mtime) / 3600
    except OSError:
        return None


def subnet_pages(svc: Service) -> dict[str, Any] | str:
    """how often the live subnet pages go up now, and the last run of their builder"""
    every, p = svc.page_every(), svc.parts
    left = {"old_packs_to_delete": len(svc.old_packs.names)} if svc.old_packs is not None else {}
    if not svc.settings.publish_details:
        return {"off": True} | left if left else "off"
    pace = {"every_minutes": None if every is None else round(every / 60, 1)} | ({"packs": svc.packs.note} if svc.packs is not None else {}) | left
    return pace if p is None else pace | {"block": p.block, "seconds": p.seconds, "left_out": {str(n): why for n, why in p.left_out.items()}, "problem": p.note}


def set_of_files(svc: Service) -> dict[str, Any] | str:
    """the set that is online (file_sets.py) and which part of it is older than its scores"""
    r = svc.prices.record if svc.prices else None
    if svc.sets is None or svc.packs is None:
        return "off"
    if r is None:
        return f"none yet; {svc.sets.note}"
    pages = {f"SN{n}": f.block for n, f in sorted(svc.packs.files.items()) if f.block < r.block}
    wallets = {f"SN{n}": x[1] for n, x in (r.trail or {}).items() if x[1] < r.block}
    return {"block": r.block, "minutes_ago": round((svc.clock() - r.at) / 60, 1), "last": svc.sets.note, "older_subnet_pages": pages or "none", "older_wallet_files": wallets or "none"}


def events_checked(svc: Service) -> dict[str, str]:
    """the last comparison of the stored events with a second node, and the one with SQD for this chain version"""
    seen, spec = svc.points.node_check(), svc.spec()
    return {"events_second_node": f"{seen[0]}, {seen[1] / 3600:.1f} hours ago" if seen else "not compared yet",
            "events_SQD": "off" if svc.sqd is None else svc.sqd.wrong(spec) or svc.sqd.proof(spec) or f"waiting: {svc.sqd.note}"}


def collect(svc: Service) -> dict[str, Any]:
    now, s = svc.clock(), svc.settings
    cursor = (svc.source.store.cursor() or (0, None))[0]
    last, states = svc.points.last_audit(), svc.states.not_ok()
    subnets = svc.points.current_subnets()
    scored = {r.sid.netuid: r.block for r in svc.outcome.results} if svc.outcome else {}
    repairs = svc.source.store.conn.execute("SELECT ts, lo, hi, netuid, reason, new_digest IS NOT NULL FROM repair ORDER BY id DESC LIMIT 15").fetchall()
    mode = svc.publisher.sink.mode
    age = backup_age_h(s.backup_dir, now)
    return ({"short_test": past.words(len(subnets))} if past.short() else {}) | {
        "time": datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d %H:%M:%S UTC"), "block": cursor, "head": svc.nodes.head,
        "behind_blocks": max(0, svc.nodes.head - cursor), "score_block": svc.outcome.block if svc.outcome else None,
        "node": svc.nodes.active.name if svc.nodes.active else None,
        "nodes": {n.name: "no answer" if n.head is None else f"{max(0, svc.nodes.head - n.head)} blocks behind" for n in svc.nodes.nodes},
        "publishing": {"mode": mode, "prices": s.publish_prices, "scores": s.publish_scores, "blocked": svc.blocked(), "failed": svc.published.failed,
                       "uploads_this_month": svc.points.puts_this_month(mode), "limit_a_month": most_uploads(s), "subnet_pages": subnet_pages(svc), "set_of_files": set_of_files(svc),
                       "prices_json": f"{svc.prices.note}, every {svc.prices.every()} s" if svc.prices else "off", "dollar_price": svc.usd.note if svc.usd else "off",
                       "price_charts": f"{svc.charts.note}; online: {svc.chart_packs.note}" if svc.charts and svc.chart_packs else "off",
                       "alignment_trends": f"{svc.trends.note}; online: {svc.trend_packs.note}" if svc.trends and svc.trend_packs else "off"},
        "holds": svc.points.open_holds(), "daily_checks": {"last_hour": svc.points.hour_cursor(), "hour_state": svc.hourly.note if svc.hourly else "off", "one_subnet_at_once": svc.hourly.early_note if svc.hourly and svc.hourly.at_once else "off", "last_day_point": svc.points.cut_cursor(), "moved_locks": svc.source.locks.words(), "state": svc.checks.note if svc.checks else "off", "without_value": svc.checks.gaps | (svc.hourly.gaps if svc.hourly else {}) if svc.checks else {}} | ({} if svc.cycle.epochs is None else {"epochs": svc.cycle.epochs.note}),
        "last_settled_score_shown": {f"SN{sid.netuid} {view.value}": f"{', '.join(h.what)} of block {h.block}: {h.why}" for (sid, view), h in (svc.shown.held if svc.shown else {}).items()},
        "links": links(svc.points, cursor),
        "not_read": [[n, ck, sign, since, "does not count" if off else "its score waits"] for n, ck, sign, since, off in svc.points.unread_rows(UNREAD_MAX)]
                    + [[n, ck, "link", "", f"stays as it is: {why}"] for n, per in sorted(svc.cycle.open_links.items()) for ck, why in sorted(per.items())]
                    + [[n, ck, "link", "", f"stays as it is: {why}"] for n, ck, why in svc.cycle.old.words()],
        "seconds_from_the_chain_to_the_site": svc.latency.words(now), "age_of_what_was_online_24_hours": svc.lag.last_day if svc.lag else {},
        "owner_positions": svc.positions.note if svc.positions else "off",
        "messages": "delivered" if not svc.alerts.deaf_for() else f"Telegram takes no message since {svc.alerts.deaf_for() / 60:.0f} minutes", "open_alerts": {k: x.text for k, x in svc.alerts.open().items()},
        "subnets": {str(x.netuid): {"status": states[x].status, "reason": states[x].reason, "attempts": states[x].attempts} if x in states
                    else {"status": "ok", "score_block": scored.get(x.netuid)} for x in subnets},
        "last_audit": None if last is None else {"block": last[0], "ok": last[1], "hours_ago": round(last[3] / 3600, 1), **last[2]}, **events_checked(svc),
        "all_hotkeys": svc.cycle.hotkeys.words(), "chain_as_we_know_it": svc.chain.note if svc.chain else "off", "chain_news": svc.news.note if svc.news else "off",
        "not_evaluated": {str(n): v for n, v in (svc.outcome.notes if svc.outcome else {}).items() if v},
        "repairs": [{"at": str(at), "blocks": f"{lo} to {hi}", "netuid": n, "reason": why, "replaced": done} for at, lo, hi, n, why, done in repairs],
        "database_tables": svc.sizes.note if svc.sizes else "off", "oldest_wallet_search_min": None if (slow := svc.cycle.search_age()) is None else round(slow[1] / 60), "disk_free_gb": {name or "all": round(gb) for name, gb in disks.free_gb(s).items()}, "backup_age_h": None if age is None else round(age, 1)}


def links(points: Any, cursor: int) -> list[list[Any]]:
    new, ended = points.links_found(cursor - 7 * 7200, cursor)
    return [[*r, what] for what, rows in (("controlled now", new), ("no longer", ended)) for r in rows]


def render(d: dict[str, Any], graph: str = "") -> str:
    def cell(v: Any) -> str:
        return html.escape(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))

    def table(rows: list[tuple[Any, ...]]) -> str:
        return "<table>" + "".join("<tr>" + "".join(f"<td>{cell(c)}</td>" for c in r) + "</tr>" for r in rows) + "</table>"
    bad = [(f"SN{n}", x["status"], f"{x.get('attempts')} attempts", x["reason"]) for n, x in d["subnets"].items() if x["status"] != "ok"]
    head = [(k.replace("_", " "), d[k]) for k in (*(("short_test",) if "short_test" in d else ()), "time", "block", "head", "behind_blocks", "score_block", "node", "nodes", "publishing", "holds", "last_settled_score_shown", "daily_checks", "seconds_from_the_chain_to_the_site", "messages", "last_audit", "events_second_node", "events_SQD", "oldest_wallet_search_min", "all_hotkeys", "database_tables", "disk_free_gb", "backup_age_h")]
    parts = [("Service", table(head)), *([("Age of the prices and scores online", graph)] if graph else []), ("Open problems", table(sorted(d["open_alerts"].items())) if d["open_alerts"] else "none"),
             ("Links of the last 7 days", table([(f"SN{n}", *r) for n, *r in d["links"]]) if d["links"] else "none"),
             ("Wallets that could not be read", table([(f"SN{n}", *r) for n, *r in d["not_read"]]) if d["not_read"] else "none"),
             (f"Subnets: {len(d['subnets']) - len(bad)} of {len(d['subnets'])} ok", table(bad) if bad else "all ok"),
             ("Last repairs", table([tuple(r.values()) for r in d["repairs"]]) if d["repairs"] else "none")]
    style = "body{font:15px system-ui;margin:2rem;max-width:70rem}td{padding:.25rem .8rem .25rem 0;vertical-align:top;border-bottom:1px solid #ddd;overflow-wrap:anywhere}"
    body = "".join(f"<h2>{html.escape(t)}</h2>{b}" for t, b in parts)
    return f'<!doctype html><html lang="en"><meta charset="utf-8"><meta http-equiv="refresh" content="60"><title>dtao-live status</title><style>{style}</style><h1>dtao-live</h1>{body}</html>'


def write(svc: Service) -> None:
    d = clean_doc(json.loads(json.dumps(collect(svc))))
    for name, text in (("status.json", json.dumps(d, indent=1)), ("status.html", render(d, svc.lag.graph if svc.lag else ""))):
        target = Path(svc.settings.status_dir) / name
        tmp = target.with_name(name + ".tmp")
        tmp.write_text(text)
        tmp.chmod(0o644)                                        # the service runs with umask 0027; a reader in another container needs this
        os.replace(tmp, target)
