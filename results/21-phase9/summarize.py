"""Print fixsites.json as compact tables (phase 9 facts)."""
import json, sys
rows = json.load(open(sys.argv[1] if len(sys.argv) > 1 else "fixsites.json"))
def short(o): return {"whole": "W", "window (read-only)": "win", "not offered": "—"}.get(o, o.replace("dropped: ", "x:"))
for r in rows:
    if "error" in r:  # fixsites.py could not measure this item: the row holds set, id (lang) and error only
        print(f"{r['set']:7} {r['id']:17} ERROR {r['error']}")
        continue
    st ={"fixed": "OK", "exhausted": "LOST"}.get(r.get("status"), r.get("status"))
    print(f"{r['set']:7} {r['id']:17} {st:5} needs={r['needs']} unc={r['uncovered_needs']} new={len(r['new_files'])} "
          f"at={r['delivered_at']} nid={'Y' if r['nodeid_resolves'] else 'N'} cand={r['ctx_2048']['candidates']} candtok={r['ctx_2048']['candidate_tokens']} "
          f"need W/w/c={r['need_whole']}/{r['need_window']}/{r['need_clusters']} recall2k/4k={'Y' if r['all_needs_whole_2048'] else 'N'}/{'Y' if r['all_needs_whole_4096'] else 'N'}")
    for s in r["sites"]:
        b2, b4 = s["b2048"], s["b4096"]
        print(f"   {('(alt) ' if s['alt_only'] else '') + s['name'][:34]:34} {s['kind'][:6]:6} L{s['span_lines']:4} tok={s['whole_tokens']:5} spread={s['needed_spread']:3} "
              f"win={s['window_tokens']:4} cl={s['clusters']}/{s['cluster_window_tokens']:4} | "
              f"2k r{b2['rank']}/{b2['of']} {short(b2['outcome']):10} ahead={b2['used_ahead']:4} ev={b2['evidence_window_covers']} | "
              f"4k r{b4['rank']}/{b4['of']} {short(b4['outcome']):10} ahead={b4['used_ahead']:4} ev={b4['evidence_window_covers']} "
              f"evd={s['evidence_to_fix_lines']} if={s['if_resolved_to_fix_lines']}")
