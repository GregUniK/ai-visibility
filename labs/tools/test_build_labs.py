"""Tests for build_labs.py's data shaping. No network: a fake API serves dicts."""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import build_labs as bl  # noqa: E402

BID = "brand-1"


class FakeAPI:
    def __init__(self, routes):
        self.routes = routes
        self.calls = 0
        self.seen = []

    def get(self, path, params=None):
        self.calls += 1
        self.seen.append((path, dict(params or {})))
        key = (path, (params or {}).get("offset"))
        if key in self.routes:
            return self.routes[key]
        if path in self.routes:
            return self.routes[path]
        raise bl.ApiError(f"404 {path}")


def entry(date, model, hit, run, comps=(), score=0, rank=None):
    return {"runId": run, "date": date, "aiModel": model, "mentioned": hit, "score": score, "rank": rank,
            "sentiment": "positive" if hit else None, "fullResponse": "Acme is good" if hit else "nothing",
            "sources": [{"url": "https://x.pt/a", "title": "A"}],
            "brandMentions": [{"entityName": n, "type": t} for n, t in comps]}


def brand_routes():
    return {
        f"/brands/{BID}/prompts": {"success": True, "data": [
            {"promptId": "p1", "promptText": "best loans", "category": "Loans", "searchIntent": "COMMERCIAL",
             "status": "active"},
            {"promptId": "p2", "promptText": "old prompt", "category": "Loans", "searchIntent": "INFORMATIONAL",
             "status": "archived"},
        ]},
        f"/brands/{BID}/prompts/p1": {"success": True, "data": {
            "summary": {"truncated": True, "historyLimit": 100},
            # newest first, as the API returns it
            "history": [
                entry("2026-10-03", "gpt-4o-mini", True, "r3", [("Rival", "competitor")], 100, 1),
                entry("2026-09-28", "gpt-4o-mini", False, "r2", [("Bank of X", "untracked")]),
                entry("2026-07-09", "gpt-4o-mini", False, "r1"),
            ]}},
    }


def test_archived_prompts_are_left_out_and_listed():
    data = bl.process_brand(FakeAPI(brand_routes()), {"id": BID, "name": "Acme"})
    assert [p["id"] for p in data["prompts"]] == ["p1"]
    assert data["inactive"] == [{"id": "p2", "text": "old prompt", "status": "archived"}]


def test_latest_result_per_model_is_the_newest_run():
    data = bl.process_brand(FakeAPI(brand_routes()), {"id": BID, "name": "Acme"})
    latest = data["prompts"][0]["models"]["gpt-4o-mini"]
    assert latest["mentioned"] is True and latest["rank"] == 1
    assert data["prompts"][0]["mentions"] == 1 and data["prompts"][0]["totalRuns"] == 3


def test_run_ids_types_and_history_cap_are_kept():
    data = bl.process_brand(FakeAPI(brand_routes()), {"id": BID, "name": "Acme"})
    entries = data["raw_history"]["prompts"][0]["entries"]
    assert [e["rid"] for e in entries] == ["r3", "r2", "r1"]
    assert data["entity_types"] == {"Rival": ["competitor"], "Bank of X": ["untracked"]}
    assert data["capped"] == [{"id": "p1", "text": "best loans"}]


def test_tracked_competitors_merge_api_list_and_mention_types():
    official = {"competitors": [{"name": "Rival", "url": "https://www.rival.pt/"},
                                {"name": "Quiet Co", "url": "https://quiet.pt"}]}
    types = {"Rival": ["competitor"], "Bank of X": ["untracked"], "Other": ["competitor"]}
    assert bl.tracked_competitors(official, types) == ["Other", "Quiet Co", "Rival"]
    assert bl.tracked_domains(official, ["Rival", "Quiet Co", "Bank of X"]) == {"Rival": "rival.pt",
                                                                                 "Quiet Co": "quiet.pt"}


@pytest.mark.parametrize("a,b,same", [
    ("Cofidis Portugal", "Cofidis", True),
    ("Younited", "Younited Credit", True),
    ("Oney Bank", "Oney", True),
    ("Banco Credibom", "Credibom", True),
    ("novobanco", "Novobanco", True),
    ("Santander", "Santander Consumer Finance", False),
    ("Caixa", "Caixa Geral de Depósitos", False),
    ("DECO", "DECO PROteste", False),
    ("Banco", "Banco CTT", False),
    ("Otterly AI", "otterly.ai", True),
    ("SEO", "SEO Labs", False),  # dropping "Labs" leaves a stub, not a company
    ("SEO.com", "SEO Labs", False),
    ("SEO", "seo", True),
    ("Hôma", "Homa", True),  # accents don't count
    ("Cételem", "Cetelem Portugal", True),
])
def test_same_name_matches_spellings_not_related_companies(a, b, same):
    assert bl.same_name(a, b) is same


@pytest.mark.parametrize("domain,stem", [
    ("era.pt", "era"), ("www.unik-seo.com", "unikseo"), ("https://foo.com.pt/x", "foo"),
    ("info.vortal.biz", "vortal"), ("app.n26.com", "n26"), ("empresas.ing.es", "ing"),
    ("base.gov.pt", "base"), ("", ""),
])
def test_domain_stem(domain, stem):
    assert bl.domain_stem(domain) == stem


def test_brand_self_names_drop_the_market_label_and_spell_the_domain():
    assert bl.brand_self_names("El Corte Inglés (Casa)", "elcorteingles.pt") == [
        "El Corte Inglés (Casa)", "El Corte Inglés"]
    assert bl.brand_self_names("ERA Imobiliaria", "era.pt") == ["ERA Imobiliaria", "ERA"]
    assert bl.brand_self_names("UniK SEO", "unik-seo.com") == ["UniK SEO"]


@pytest.mark.parametrize("name,brand,domain,self_", [
    ("ERA Portugal", "ERA Imobiliaria", "era.pt", True),
    ("Adelante Shoes", "Adelante", "adelanteshoes.com", True),
    ("El Corte Inglés Portugal", "El Corte Inglés (Sport)", "elcorteingles.pt", True),
    ("WiZink Bank", "WiZink (España)", "wizink.es", True),
    ("Century 21 Portugal", "ERA Imobiliaria", "era.pt", False),
    ("SEO", "UniK SEO", "unik-seo.com", False),
])
def test_is_self_name(name, brand, domain, self_):
    assert bl.is_self_name(name, brand, domain) is self_


def test_alias_knows_the_brand_by_its_domain_and_keeps_stubs_apart():
    alias, aliases = bl.make_alias("ERA Imobiliaria", ["SEO Labs", "Century 21 Portugal"], {}, "era.pt")
    assert alias("ERA Portugal") is None
    assert alias("SEO") == "SEO" and alias("SEO.com") == "SEO.com"
    assert alias("Century 21") == "Century 21 Portugal"
    assert {k: sorted(v) for k, v in aliases.items()} == {
        "ERA Imobiliaria": ["ERA", "ERA Portugal"], "Century 21 Portugal": ["Century 21"]}


def test_a_word_of_the_brand_name_alone_is_the_category_not_a_competitor():
    alias, aliases = bl.make_alias("UniK SEO", ["SEO Labs"], {}, "unik-seo.com")
    assert alias("SEO") is None and alias("seo") is None
    assert alias("SEO.com") == "SEO.com" and alias("SEO Labs") == "SEO Labs"
    assert dict(aliases) == {}
    alias, _ = bl.make_alias("Credibom", [], {}, "credibom.pt")  # a one-word name has no such words
    assert alias("Cofidis") == "Cofidis"


def test_brand_context_finds_the_name_without_its_label():
    text = "x" * 500 + " A El Corte Inglés tem ótimas lojas."
    ctx = bl._brand_context(text, ["El Corte Inglés (Casa)", "El Corte Inglés"], 100)
    assert "El Corte Inglés tem" in ctx and ctx.startswith("…")
    # a short name must be written as the brand writes it: "era" is a word
    assert bl._brand_context("Esta era a melhor. " + "y" * 300, ["ERA"], 40) == ("Esta era a melhor. " + "y" * 300)[:40]


def test_tracked_lists_and_domains_follow_same_name():
    official = {"competitors": [{"name": "Younited Credit", "url": "https://younited-credit.pt"},
                                {"name": "Banco CTT", "url": "https://bancoctt.pt"}]}
    types = {"Younited": ["untracked"], "Banco": ["untracked"]}
    assert bl.tracked_competitors(official, types) == ["Banco CTT", "Younited", "Younited Credit"]
    assert bl.tracked_domains(official, ["Younited", "Banco"]) == {"Younited": "younited-credit.pt"}


def test_alias_prefers_competitor_id_then_names():
    alias, aliases = bl.make_alias("Credibom", ["Younited Credit", "Cofidis", "Oney"], {"id-1": "Cofidis"})
    assert alias("Something Odd", "id-1") == "Cofidis"
    assert alias("Banco Credibom") is None and alias("Credibom") is None
    assert alias("Younited") == "Younited Credit"
    assert alias("Cofidis Portugal") == "Cofidis"
    assert alias("Banco CTT") == "Banco CTT"
    assert {k: sorted(v) for k, v in aliases.items()} == {
        "Cofidis": ["Cofidis Portugal", "Something Odd"], "Credibom": ["Banco Credibom"],
        "Younited Credit": ["Younited"]}


def test_process_brand_applies_aliases_and_counts_a_name_once_per_answer():
    routes = brand_routes()
    routes[f"/brands/{BID}/prompts/p1"]["data"]["history"][1]["brandMentions"] = [
        {"entityName": "Banco Credibom", "type": "untracked"}, {"entityName": "Rival Portugal", "type": "untracked"},
        {"entityName": "Rival", "type": "competitor", "competitorId": "c-rival"},
        {"entityName": "Younited", "type": "untracked"}]
    data = bl.process_brand(FakeAPI(routes), {"id": BID, "name": "Credibom"}, ["Rival", "Younited Credit"],
                            {"c-rival": "Rival"})
    by_name = {c["name"]: c["mentions"] for c in data["competitors"]}
    assert "Banco Credibom" not in by_name and "Younited" not in by_name
    assert by_name["Rival"] == 2  # "Rival Portugal" and "Rival" in one answer count once, plus the newest run
    assert data["raw_history"]["prompts"][0]["entries"][1]["comps"] == ["Rival", "Younited Credit"]
    assert data["aliases"] == {"Credibom": ["Banco Credibom"], "Rival": ["Rival Portugal"],
                               "Younited Credit": ["Younited"]}


def test_no_active_prompts_stops_the_build():
    routes = brand_routes()
    routes[f"/brands/{BID}/prompts"]["data"] = [p for p in routes[f"/brands/{BID}/prompts"]["data"]
                                                if p["status"] != "active"]
    with pytest.raises(bl.ApiError):
        bl.process_brand(FakeAPI(routes), {"id": BID, "name": "Acme"})


def test_most_prompt_details_failing_stops_the_build():
    routes = brand_routes()
    del routes[f"/brands/{BID}/prompts/p1"]
    with pytest.raises(bl.ApiError):
        bl.process_brand(FakeAPI(routes), {"id": BID, "name": "Acme"})


def _prompt(pid, dates, models):
    return {"id": pid, "entries": [{"date": d, "model": m} for d in dates for m in models]}


def test_partial_runs_does_not_flag_a_model_after_it_was_dropped():
    prompts = [_prompt(f"p{i}", "abcd", "xy") for i in range(5)] + [_prompt(f"z{i}", "ab", "z") for i in range(5)]
    assert bl.partial_runs(prompts) == []


def test_partial_runs_skips_dates_cut_by_the_history_cap():
    # 2 prompts at the 100-run cap keep only dates b-d, so date "a" looks thin without the floor.
    prompts = [_prompt(f"p{i}", "abcd", "xy") for i in range(4)] + [_prompt(f"c{i}", "bcd", "xy") for i in range(2)]
    assert bl.partial_runs(prompts) != []  # without telling it which prompts are capped
    assert bl.partial_runs(prompts, capped_ids=[f"c{i}" for i in range(2)]) == []


def test_partial_runs_flags_missing_and_low_models_only():
    def p(entries):
        return {"entries": [{"date": d, "model": m} for d, m in entries]}
    prompts = []
    for i in range(10):
        e = [("2026-08-01", "aio"), ("2026-08-01", "gpt"), ("2026-08-06", "gpt"), ("2026-08-11", "gpt"),
             ("2026-08-11", "aio")]
        if i < 4:
            e.append(("2026-08-06", "aio"))  # aio answered only 4 of 10 on 08-06
        prompts.append(p(e))
    prompts.append(p([("2026-08-11", "new-model")]))  # starts late: never flagged before it began
    notes = bl.partial_runs(prompts)
    assert notes == [{"date": "2026-08-06", "model": "aio", "count": 4, "typical": 10}]


def test_partial_runs_checks_only_run_dates():
    # Adelante's shape: 10 days of 3 prompts a day, then 4 full runs of all 30 prompts, where
    # model y answered only 13 on the third. The daily dates are not runs; the short run is.
    entries = {i: [] for i in range(30)}
    for day in range(10):
        for i in range(day * 3, day * 3 + 3):
            entries[i] += [{"date": f"a{day}", "model": m} for m in "xy"]
    for run in range(4):
        for i in range(30):
            entries[i] += [{"date": f"b{run}", "model": m} for m in "xy" if not (run == 2 and m == "y" and i >= 13)]
    prompts = [{"id": f"p{i}", "entries": e} for i, e in entries.items()]
    assert bl.partial_runs(prompts) == [{"date": "b2", "model": "y", "count": 13, "typical": 30}]


def test_partial_runs_flags_a_missing_model_after_the_prompt_set_grew():
    # 20 prompts for 10 runs, then 60 for 3 runs; model y is missing from one of the later runs
    prompts = [{"id": f"p{i}", "entries": ([{"date": f"a{r}", "model": m} for r in range(10) for m in "xy"]
                                           if i < 20 else []) +
                [{"date": f"b{r}", "model": m} for r in range(3) for m in "xy" if not (r == 1 and m == "y")]}
               for i in range(60)]
    assert bl.partial_runs(prompts) == [{"date": "b1", "model": "y", "count": 0, "typical": 60}]


def test_partial_runs_flags_a_model_missing_from_a_run():
    prompts = [{"entries": [{"date": d, "model": m} for d in ("a", "b", "c") for m in ("x", "y")
                            if not (d == "b" and m == "y")]} for _ in range(5)]
    assert bl.partial_runs(prompts) == [{"date": "b", "model": "y", "count": 0, "typical": 5}]


def test_fanout_pages_and_sums_coverage_once_per_prompt():
    def page(queries, has_more, total=10):
        return {"data": {"queries": queries, "responseSummary": {"total": total, "captured": 2, "not_recorded": 8},
                         "typesPending": 1, "supportedModels": [{"model": "ChatGPT"}, {"model": "Gemini"}]},
                "pagination": {"limit": 2, "hasMore": has_more}}
    q = lambda n: {"promptId": "p1", "runId": "r3", "model": "ChatGPT", "query": f"q{n}", "sequence": n}
    routes = {
        (f"/brands/{BID}/prompts/p1/fanout-queries", 0): page([q(1), q(2)], True),
        (f"/brands/{BID}/prompts/p1/fanout-queries", 2): page([q(3)], False),
    }
    res = bl.fetch_fanout(FakeAPI(routes), BID, ["p1", "p-missing"], page_size=2)
    assert [x["query"] for x in res["queries"]] == ["q1", "q2", "q3"]
    assert res["coverage"] == {"total": 10, "captured": 2, "not_recorded": 8}
    assert res["typesPending"] == 1
    assert res["errors"] == ["p-missing"]


def test_compact_fanout_joins_each_search_to_its_run():
    raw = [{"id": "p1", "entries": [{"rid": "r3", "date": "2026-10-03", "model": "gpt-4o-mini", "hit": True},
                                    {"rid": "r9", "date": "2026-10-03", "model": "gemini-2.5-flash", "hit": False}]}]
    queries = [
        {"promptId": "p1", "runId": "r9", "model": "Gemini", "query": "b  query", "sequence": 1, "type": "howto",
         "kind": "search", "createdAt": "2026-10-03T01:00:00Z"},
        {"promptId": "p1", "runId": "r3", "model": "ChatGPT", "query": "a query", "sequence": 2, "type": None,
         "kind": "search", "createdAt": "2026-10-03T01:00:00Z"},
        {"promptId": "p1", "runId": "unknown", "model": "ChatGPT", "query": "c", "sequence": 1,
         "createdAt": "2026-10-04T02:00:00Z"},
    ]
    out = bl.compact_fanout(queries, raw)
    assert [(o["r"], o["m"], o["h"], o["d"], o["q"]) for o in out] == [
        ("r3", "gpt-4o-mini", True, "2026-10-03", "a query"),
        ("r9", "gemini-2.5-flash", False, "2026-10-03", "b query"),
        ("unknown", "gpt-4o-mini", None, "2026-10-04", "c"),
    ]


def test_render_escapes_data_and_fills_in_one_pass():
    template = "<script>const L=%%LABS%%;const R=%%RAW_HISTORY%%;</script><title>%%REPORT_TITLE%%</title>"
    brands = [{"key": "acme", "name": "Acme", "domain": "acme.pt"}]
    raw = {"x": "</script><!-- %%LABS%% <b>"}
    html = bl.render(template, brands, "A & B", {}, {}, {}, {}, {}, raw, {"k": 1})
    assert "</script><!--" not in html and "\\u003c/script>\\u003c!--" in html
    assert "%%LABS%%" in html  # text inside the data is left alone, not filled
    assert "<title>A &amp; B</title>" in html
    with pytest.raises(ValueError):
        bl.render(template + "%%ACTIONS%%", brands, "T", {}, {}, {}, {}, {}, {}, {})


def test_live_edition_has_no_labs_badge():
    template = "<header>%%EDITION_BADGE%%</header><title>%%REPORT_TITLE%%</title>"
    brands = [{"key": "acme", "name": "Acme", "domain": "acme.pt"}]
    labs = bl.render(template, brands, "T", {}, {}, {}, {}, {}, {}, {})
    live = bl.render(template, brands, "T", {}, {}, {}, {}, {}, {}, {}, live=True)
    assert ">Labs</span>" in labs and "Labs" not in live
    assert "%%EDITION_BADGE%%" in bl.TEMPLATE.read_text(encoding="utf-8")


def test_main_live_builds_configs_into_the_repo_root(tmp_path, monkeypatch):
    (tmp_path / "configs").mkdir()
    (tmp_path / "labs").mkdir()
    (tmp_path / "configs" / "a.json").write_text('{"brands": [{"id": "x", "name": "A", "key": "a", "domain": "a.pt"}]}',
                                                  encoding="utf-8")
    (tmp_path / "configs" / "p.json").write_text('{"paused": true, "brands": []}', encoding="utf-8")
    monkeypatch.setattr(bl, "LABS_DIR", tmp_path / "labs")
    monkeypatch.setattr(bl, "_api_for", lambda cfg, fixtures: None)
    built = []
    monkeypatch.setattr(bl, "build_report", lambda cfg, api, out, live=False: built.append((out, live)))
    bl.main(["--live", "--all"])
    assert built == [(tmp_path / "a" / "index.html", True)]


def test_main_keeps_building_other_clients_when_one_fails(tmp_path, monkeypatch, capsys):
    configs = tmp_path / "configs"
    configs.mkdir()
    (configs / "a.json").write_text('{"brands": [{"id": "x", "name": "A", "key": "a", "domain": "a.pt"}],'
                                    ' "api_key_env": "NOT_SET_ANYWHERE"}', encoding="utf-8")
    (configs / "b.json").write_text('{"paused": true, "brands": []}', encoding="utf-8")
    monkeypatch.setattr(bl, "LABS_DIR", tmp_path)
    monkeypatch.delenv("NOT_SET_ANYWHERE", raising=False)
    built = []
    monkeypatch.setattr(bl, "build_report", lambda cfg, api, out, live=False: built.append(out))
    with pytest.raises(SystemExit) as exit_info:
        bl.main(["--all"])
    assert "1 labs report(s) failed: a" in str(exit_info.value)
    assert "b: paused" in capsys.readouterr().out and built == []


def _grouped_configs(tmp_path, monkeypatch):
    configs = tmp_path / "configs"
    configs.mkdir()
    (tmp_path / "labs").mkdir()
    brand = '"brands": [{"id": "x", "name": "N", "key": "n", "domain": "n.pt"}]'
    (configs / "always.json").write_text("{" + brand + "}", encoding="utf-8")
    (configs / "monday.json").write_text('{"refresh_group": "mon", ' + brand + "}", encoding="utf-8")
    (configs / "thursday.json").write_text('{"refresh_group": "thu", ' + brand + "}", encoding="utf-8")
    monkeypatch.setattr(bl, "LABS_DIR", tmp_path / "labs")
    monkeypatch.setattr(bl, "_api_for", lambda cfg, fixtures: None)
    built = []
    monkeypatch.setattr(bl, "build_report", lambda cfg, api, out, live=False: built.append(out.parent.name))
    return configs, built


def test_group_builds_only_that_days_reports_plus_the_ungrouped(tmp_path, monkeypatch, capsys):
    _, built = _grouped_configs(tmp_path, monkeypatch)
    bl.main(["--live", "--all", "--group", "mon"])
    assert built == ["always", "monday"]
    assert "thursday: skipped, built on the thu run" in capsys.readouterr().out
    built.clear()
    bl.main(["--live", "--all", "--group", "thu"])
    assert built == ["always", "thursday"]


def test_without_a_group_every_report_is_built(tmp_path, monkeypatch):
    _, built = _grouped_configs(tmp_path, monkeypatch)
    bl.main(["--live", "--all"])
    bl.main(["--live", "--all", "--group", "all"])
    assert built == ["always", "monday", "thursday"] * 2


def test_only_builds_the_slugs_with_that_prefix(tmp_path, monkeypatch):
    _, built = _grouped_configs(tmp_path, monkeypatch)
    bl.main(["--live", "--all", "--only", "mon"])
    assert built == ["monday"]
    with pytest.raises(SystemExit):
        bl.main(["--live", "--all", "--only", "nothing-starts-like-this"])


def test_an_unknown_refresh_group_fails_loudly_instead_of_never_building(tmp_path, monkeypatch, capsys):
    configs, built = _grouped_configs(tmp_path, monkeypatch)
    (configs / "typo.json").write_text('{"refresh_group": "tue", "brands": []}', encoding="utf-8")
    with pytest.raises(SystemExit) as exit_info:
        bl.main(["--live", "--all", "--group", "mon"])
    assert "1 live report(s) failed: typo" in str(exit_info.value)
    assert "refresh_group 'tue'" in capsys.readouterr().out
    assert built == ["always", "monday"]  # the others still build


def test_every_live_config_has_a_known_refresh_group_or_none():
    for path in sorted((bl.LABS_DIR.parent / "configs").glob("*.json")):
        group = json.loads(path.read_text(encoding="utf-8")).get("refresh_group")
        assert group is None or group in bl.REFRESH_GROUPS, path.name


def test_a_config_can_slow_the_api_pace(monkeypatch):
    pytest.importorskip("requests")
    monkeypatch.setenv("SOME_KEY", "k")
    assert bl._api_for({"api_key_env": "SOME_KEY"}, None).min_interval == bl.MIN_INTERVAL
    assert bl._api_for({"api_key_env": "SOME_KEY", "min_interval": 3.1}, None).min_interval == 3.1


def test_citation_types_are_counted_per_citation_like_the_page_filters_do():
    # the same URL cited under different titles can classify differently; the totals must equal a
    # recount of the raw entries, or "All data" and a range covering every run disagree
    routes = brand_routes()
    history = routes[f"/brands/{BID}/prompts/p1"]["data"]["history"]
    for e, title in zip(history, ["Best loans: top 10 compared", "Loans", "Top 5 lenders ranked"]):
        e["sources"] = [{"url": "https://x.pt/a", "title": title}]
    data = bl.process_brand(FakeAPI(routes), {"id": BID, "name": "Credibom"}, [], {})
    counts = {"pt": {}, "ct": {}}
    for p in data["raw_history"]["prompts"]:
        for e in p["entries"]:
            for s in e["srcs"]:
                for k in counts:
                    counts[k][s[k]] = counts[k].get(s[k], 0) + 1
    got_ct = {x["type"]: x["count"] for x in data["citations"]["contentTypes"]}
    got_pt = {x["type"]: x["count"] for x in data["citations"]["domainTypes"]}
    assert got_ct == counts["ct"] and got_pt == counts["pt"]
    assert len(got_ct) > 1  # the titles really do classify differently
    model_ct = {x["type"]: x["count"] for x in data["modelCitations"]["gpt-4o-mini"]["contentTypes"]}
    assert model_ct == counts["ct"]


# ─── 30-day verdict and citation details ──────────────────────────────

def sse(obj, is_error=False):
    """The body the tool server sends: one server-sent event carrying a JSON-RPC result."""
    import json
    rpc = {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": json.dumps(obj)}],
                                                 "isError": is_error}}
    return "event: message\ndata: " + json.dumps(rpc) + "\n\n"


def what_moved_doc(label="normal_swing", change=1):
    return {"brandId": BID, "rulesVersion": "v1", "previous": {"from": "2026-10-06", "to": "2026-11-04"},
            "current": {"from": "2026-11-05", "to": "2026-12-04"}, "models": [],
            "summary": {"headline": "Visibility is holding steady.", "engines": "Every engine held steady."},
            "rows": [
                {"scope": "headline", "name": "Overall", "aiModel": None, "label": label, "title": "Normal swing",
                 "previous": 24, "current": 24 + change, "change": change, "likelyRange": [-2, 5.3],
                 "explainer": "AI answers vary day to day."},
                {"scope": "engine", "name": "Gemini", "aiModel": "gemini-2.5-flash", "label": "real_change",
                 "title": "Real change", "previous": 10, "current": 30, "change": 20, "explainer": "x"},
            ],
            "daily": [{"date": "2026-11-05", "score": 24}] * 60}


def sources_doc():
    return {"brandId": BID, "window": {"from": "2026-11-04", "to": "2026-12-04", "days": 30}, "limit": 100,
            "returned": 3, "totals": {"totalDomains": 1550, "totalCitations": 15970, "gapCount": 182},
            "sources": [
                {"domain": "Agencies.Semrush.com", "citationCount": 929, "influenceScore": 82, "status": "WIN",
                 "brandCitations": 475, "competitorCitations": 269, "domainType": "Software & Tools",
                 "ownership": "thirdParty"},
                {"domain": "rival.pt", "citationCount": 40, "status": "GAP", "brandCitations": 0,
                 "competitorCitations": 31, "domainType": "Marketing Agencies", "ownership": "competitor"},
                {"domain": "odd.pt", "citationCount": 3, "status": "MAYBE", "ownership": "someone"},
            ]}


def urls_doc():
    return {"brandId": BID, "window": {"from": "2026-11-04", "to": "2026-12-04", "days": 30}, "limit": 100,
            "returned": 3, "totals": {"totalUrls": 3500, "totalCitations": 15970},
            "urls": [
                {"url": "https://orbis.agency/pt/blog/agencias", "domain": "orbis.agency",
                 "title": "As 35 melhores agências de marketing digital (2026)", "domainType": "Marketing Agencies",
                 "citationCount": 402, "brandCitations": 185, "competitorCitations": 91,
                 "models": ["gpt-4o-mini", "sonar", 7]},
                {"url": "javascript:alert(1)", "domain": "x.pt", "citationCount": 1},
                {"url": "https://nobrand.pt/a", "citationCount": 5, "models": []},
            ]}


def test_tool_body_reads_the_event_and_keeps_accents():
    got = bl.parse_mcp_tool_body(sse({"title": "agências"}))
    assert got == {"title": "agências"}
    assert bl.parse_mcp_tool_body('{"result": {"content": [{"type": "text", "text": "{\\"a\\": 1}"}]}}') == {"a": 1}


def test_tool_body_failures_are_told_apart():
    with pytest.raises(bl.InsightUnavailable):
        bl.parse_mcp_tool_body(sse("Brand not found for this key", is_error=True))
    with pytest.raises(bl.ApiError) as e:
        bl.parse_mcp_tool_body(sse("Unknown tool list_top_sources", is_error=True))
    assert not isinstance(e.value, bl.InsightUnavailable)
    with pytest.raises(bl.ApiError, match="refused"):
        bl.parse_mcp_tool_body('data: {"error": {"message": "bad key"}}')
    with pytest.raises(bl.ApiError, match="not JSON"):
        bl.parse_mcp_tool_body("<html>502</html>")


def test_mcp_tool_decodes_the_answer_as_utf8_whatever_requests_guesses():
    class Resp:
        status_code = 200
        headers = {}
        content = sse({"t": "agências"}).encode("utf-8")
        text = content.decode("latin-1")  # what requests returns for a stream that names no charset

    class Session:
        def post(self, url, **kw):
            self.sent = (url, kw)
            return Resp()

    api = bl.TrackerAPI.__new__(bl.TrackerAPI)
    api.api_key, api.min_interval, api.retries, api.timeout, api.calls = "k", 0, 1, 5, 0
    api._session, api._last = Session(), 0.0
    import threading
    api._lock = threading.Lock()
    assert api.mcp_tool("list_cited_urls", {"brandId": "b"}) == {"t": "agências"}
    url, kw = api._session.sent
    assert url == bl.MCP_URL and kw["headers"]["Authorization"] == "Bearer k" and "X-API-Key" not in kw["headers"]


def test_what_moved_keeps_numbers_and_labels_and_words_nothing_itself():
    got = bl.parse_what_moved(what_moved_doc())
    assert got["current"] == {"from": "2026-11-05", "to": "2026-12-04"}
    assert got["overall"] == {"scope": "headline", "name": "Overall", "aiModel": None, "label": "normal_swing",
                              "previous": 24, "current": 25, "change": 1}
    assert [(r["aiModel"], r["label"], r["change"]) for r in got["engines"]] == [("gemini-2.5-flash", "real_change", 20)]
    text = str(got)
    assert "holding steady" not in text and "vary day to day" not in text and "daily" not in text


def test_what_moved_unreadable_answers_give_nothing():
    assert bl.parse_what_moved(None) is None and bl.parse_what_moved([]) is None
    no_overall = what_moved_doc()
    no_overall["rows"] = no_overall["rows"][1:]
    assert bl.parse_what_moved(no_overall) is None
    no_period = what_moved_doc()
    del no_period["previous"]
    assert bl.parse_what_moved(no_period) is None
    unknown = what_moved_doc(label="brand_new_label")
    assert bl.parse_what_moved(unknown)["overall"]["label"] is None  # shown without a verdict, not guessed
    unmeasured = what_moved_doc()
    unmeasured["rows"][0].update(previous=None, current=None, change=None)
    assert bl.parse_what_moved(unmeasured)["overall"]["current"] is None  # unknown is never 0


def test_top_sources_keep_owner_status_and_the_split():
    got = bl.parse_top_sources(sources_doc())
    assert got["window"] == {"from": "2026-11-04", "to": "2026-12-04", "days": 30}
    assert got["totalDomains"] == 1550 and got["gapCount"] == 182
    first, gap, odd = got["sources"]
    assert first == {"domain": "agencies.semrush.com", "citations": 929, "status": "WIN", "ownership": "thirdParty",
                     "domainType": "Software & Tools", "brandCitations": 475, "competitorCitations": 269}
    assert gap["status"] == "GAP" and gap["ownership"] == "competitor" and gap["brandCitations"] == 0
    assert odd["status"] is None and odd["ownership"] is None and odd["brandCitations"] is None
    assert bl.parse_top_sources({"sources": "no"}) is None and bl.parse_top_sources(None) is None


def test_cited_urls_keep_only_http_pages_and_clean_models():
    got = bl.parse_cited_urls(urls_doc())
    assert got["totalUrls"] == 3500
    assert [u["url"] for u in got["urls"]] == ["https://orbis.agency/pt/blog/agencias", "https://nobrand.pt/a"]
    first, second = got["urls"]
    assert first["title"] == "As 35 melhores agências de marketing digital (2026)"
    assert first["models"] == ["gpt-4o-mini", "sonar"] and first["brandCitations"] == 185
    assert second["domain"] == "nobrand.pt" and second["title"] is None and second["brandCitations"] is None
    assert bl.parse_cited_urls({"urls": 3}) is None


def test_the_tracker_name_never_reaches_the_insights():
    wm = what_moved_doc()
    wm["rows"][1]["name"] = "Gemini via PeekaBoo"
    src = sources_doc()
    src["sources"][0]["domainType"] = "Peek a Boo tools"
    src["sources"].append({"domain": "app.peekaboo.io", "citationCount": 2})
    urls = urls_doc()
    urls["urls"][0]["title"] = "Why PEEKABOO matters"
    urls["urls"].append({"url": "https://www.aipeekaboo.com/blog", "citationCount": 9})
    out = [bl.parse_what_moved(wm), bl.parse_top_sources(src), bl.parse_cited_urls(urls)]
    import json
    blob = json.dumps(out)
    assert not bl.VENDOR_RE.search(blob)
    assert out[0]["engines"][0]["name"] == "Gemini via"
    assert [s["domain"] for s in out[1]["sources"]] == ["agencies.semrush.com", "rival.pt", "odd.pt"]
    assert len(out[2]["urls"]) == 2


@pytest.mark.parametrize("text", ["Peek-a-Boo", "peek_a_boo", "peek.a.boo", "p e e k a b o o", "PEEKABOO",
                                  "Peek​a​boo", "peek a  boo"])
def test_every_spelling_of_the_tracker_name_is_caught(text):
    assert bl.VENDOR_RE.search(text)
    assert bl._txt(f"Gemini via {text} tools") == "Gemini via tools"  # stripped, one space left
    src = {"sources": [{"domain": f"www.{text.replace(' ', '')}.com", "citationCount": 1}, {"domain": "ok.pt"}]}
    assert [s["domain"] for s in bl.parse_top_sources(src)["sources"]] == ["ok.pt"]


def test_ordinary_words_are_not_mistaken_for_the_tracker_name():
    for text in ("peek", "a boo-boo", "peak a boom", "Peeking at books", "keep a book"):
        assert not bl.VENDOR_RE.search(text), text


def test_cited_page_domain_and_models_are_checked_too():
    doc = {"urls": [{"url": "https://x.com/a", "domain": "peekaboo.io", "citationCount": 1},
                    {"url": "https://y.com/a", "domain": "y.com", "models": ["sonar", "peekaboo-model"]}]}
    got = bl.parse_cited_urls(doc)
    assert [u["domain"] for u in got["urls"]] == ["y.com"] and got["urls"][0]["models"] == ["sonar"]


def test_a_stream_with_a_notification_before_the_answer_still_reads():
    import json
    note = "event: message\ndata: " + json.dumps({"jsonrpc": "2.0", "method": "notifications/progress",
                                                  "params": {"progress": 1}}) + "\n\n"
    assert bl.parse_mcp_tool_body(note + sse({"ok": 1})) == {"ok": 1}
    two_line = ("event: message\ndata: {\"jsonrpc\": \"2.0\", \"id\": 1,\ndata: \"result\": {\"content\": "
                "[{\"type\": \"text\", \"text\": \"{\\\"a\\\": 2}\"}]}}\n\n")
    assert bl.parse_mcp_tool_body(two_line) == {"a": 2}


def test_a_key_or_plan_problem_is_not_read_as_a_brand_with_nothing():
    for msg in ("MCP access not enabled for this API key", "tool not enabled on your plan"):
        with pytest.raises(bl.ApiError) as e:
            bl.parse_mcp_tool_body(sse(msg, is_error=True))
        assert not isinstance(e.value, bl.InsightUnavailable), msg
    for msg in ("AI analysis not enabled for this brand", "No data for this brand yet"):
        with pytest.raises(bl.InsightUnavailable):
            bl.parse_mcp_tool_body(sse(msg, is_error=True))


def test_the_rendered_page_never_carries_the_tracker_name_from_the_insights():
    wm = what_moved_doc()
    wm["rows"][1]["name"] = "Gemini (Peek-a-Boo)"
    src, urls = sources_doc(), urls_doc()
    src["sources"][0]["domainType"] = "peek a boo tools"
    urls["urls"][0]["title"] = "PEEKABOO guide"
    labs = {"a": {"insights": {"whatMoved": bl.parse_what_moved(wm), "topSources": bl.parse_top_sources(src),
                               "citedUrls": bl.parse_cited_urls(urls)}}}
    html = bl.render(bl.TEMPLATE.read_text(encoding="utf-8"), [{"key": "a", "name": "A", "domain": "a.pt"}], "T",
                     {}, {}, {}, {}, {}, {}, labs, live=True)
    assert not bl.VENDOR_RE.search(html)


class FakeResp:
    def __init__(self, status, body=b"{}", headers=None):
        self.status_code, self.content, self.headers = status, body, headers or {}
        self.text = body.decode("utf-8", "replace")

    def json(self):
        import json
        return json.loads(self.content)


def api_with(responses, monkeypatch, retries=3):
    import threading
    api = bl.TrackerAPI.__new__(bl.TrackerAPI)
    api.api_key, api.min_interval, api.retries, api.timeout, api.calls = "k", 0, retries, 5, 0
    api._lock, api._last = threading.Lock(), 0.0
    queue = list(responses)

    class Session:
        def get(self, url, **kw):
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        post = get

    api._session = Session()
    slept = []
    monkeypatch.setattr(bl.time, "sleep", lambda s: slept.append(s))
    return api, slept


def test_get_still_retries_rate_limits_and_server_errors_and_names_client_errors(monkeypatch):
    api, slept = api_with([FakeResp(429, headers={"X-RateLimit-Reset": "0"}), FakeResp(503), FakeResp(200, b'{"a": 1}')],
                          monkeypatch)
    assert api.get("/x") == {"a": 1}
    assert slept == [1, 4] and api.calls == 3  # 429 waits at least 1 s; a 5xx on the 2nd attempt backs off 2 * 2 s
    api, _ = api_with([FakeResp(404, b"nope")], monkeypatch)
    with pytest.raises(bl.ApiError) as e:
        api.get("/x")
    assert e.value.status == 404 and "GET /x -> HTTP 404: nope" in str(e.value)
    api, _ = api_with([FakeResp(500), FakeResp(500)], monkeypatch, retries=2)
    with pytest.raises(bl.ApiError, match=r"GET /x failed after 2 attempts \(HTTP 500\)"):
        api.get("/x")
    api, _ = api_with([FakeResp(200, b"<html>")], monkeypatch)
    with pytest.raises(bl.ApiError, match="but not JSON"):
        api.get("/x")


def test_tool_calls_share_the_retry_rules(monkeypatch):
    api, _ = api_with([ConnectionError("blip"), FakeResp(200, sse({"ok": 1}).encode())], monkeypatch)
    assert api.mcp_tool("list_top_sources", {}) == {"ok": 1} and api.calls == 2


def test_a_missing_tool_server_is_a_failure_but_a_brand_without_what_moved_is_not():
    class NoRoute:
        def get(self, path, params=None):
            raise bl.ApiError("GET what-moved -> HTTP 404", status=404)

        def mcp_tool(self, name, args):
            raise bl.ApiError("MCP list -> HTTP 404", status=404)

    out, failed = bl.fetch_insights(NoRoute(), BID)
    assert failed == ["citing sites", "cited pages"] and out["whatMoved"] is None


class InsightAPI:
    """get() serves what-moved, mcp_tool() the two lists; each can be told to fail."""

    def __init__(self, **fail):
        self.fail, self.seen = fail, []

    def get(self, path, params=None):
        self.seen.append((path, params))
        if "what_moved" in self.fail:
            raise self.fail["what_moved"]
        return {"success": True, "data": what_moved_doc()}

    def mcp_tool(self, name, args):
        self.seen.append((name, args))
        key = {"list_top_sources": "top_sources", "list_cited_urls": "cited_urls"}[name]
        if key in self.fail:
            raise self.fail[key]
        return sources_doc() if key == "top_sources" else urls_doc()


def test_fetch_insights_reads_three_things_over_thirty_days():
    api = InsightAPI()
    out, failed = bl.fetch_insights(api, BID)
    assert failed == [] and all(out[k] for k in ("whatMoved", "topSources", "citedUrls"))
    assert api.seen == [(f"/brands/{BID}/what-moved", {"days": 30}),
                        ("list_top_sources", {"brandId": BID, "days": 30, "limit": 100}),
                        ("list_cited_urls", {"brandId": BID, "days": 30, "limit": 100})]


def test_a_failing_insight_costs_its_section_and_is_named():
    api = InsightAPI(top_sources=bl.ApiError("tool error: boom"), what_moved=bl.ApiError("HTTP 403", status=403))
    out, failed = bl.fetch_insights(api, BID)
    assert out["whatMoved"] is None and out["topSources"] is None and out["citedUrls"]["urls"]
    assert failed == ["what moved", "citing sites"]


def test_a_brand_the_tracker_has_nothing_for_is_not_a_failure():
    api = InsightAPI(what_moved=bl.ApiError("HTTP 404", status=404),
                     top_sources=bl.InsightUnavailable("Brand not found"))
    out, failed = bl.fetch_insights(api, BID)
    assert failed == [] and out["whatMoved"] is None and out["topSources"] is None and out["citedUrls"]


def test_an_answer_with_an_unexpected_shape_is_a_failure_not_an_empty_section():
    class Odd(InsightAPI):
        def mcp_tool(self, name, args):
            return {"something": "else"}

    out, failed = bl.fetch_insights(Odd(), BID)
    assert out["topSources"] is None and out["citedUrls"] is None
    assert failed == ["citing sites", "cited pages"]


def test_fixture_api_serves_the_new_endpoints(tmp_path):
    import json
    (tmp_path / "what-moved.json").write_text(json.dumps({"success": True, "data": what_moved_doc()}), encoding="utf-8")
    (tmp_path / "top-sources.json").write_text(json.dumps(sources_doc()), encoding="utf-8")
    api = bl.FixtureAPI(tmp_path)
    out, failed = bl.fetch_insights(api, BID)
    assert out["whatMoved"] and out["topSources"] and failed == ["cited pages"]  # no cited-urls.json saved


def test_data_from_leaves_out_older_runs():
    data = bl.process_brand(FakeAPI(brand_routes()), {"id": BID, "name": "Acme"}, since="2026-09-28")
    assert [e["rid"] for e in data["raw_history"]["prompts"][0]["entries"]] == ["r3", "r2"]
    assert data["prompts"][0]["totalRuns"] == 2
    assert data["raw_history"]["runDates"] == ["2026-09-28", "2026-10-03"]


def test_window_for_picks_the_smallest_window_holding_data_from():
    from datetime import date
    today = date(2026, 12, 10)
    assert bl.window_for(None, today) == "90d"
    assert bl.window_for("2026-12-08", today) == "7d"
    assert bl.window_for("2026-12-04", today) == "7d"
    assert bl.window_for("2026-12-03", today) == "30d"
    assert bl.window_for("2026-08-01", today) == "90d"


def test_fetch_official_cuts_the_daily_series_at_data_from():
    routes = {f"/brands/{BID}{s}": {"data": {}} for s in ("/visibility", "/visibility/by-model", "/competitors", "/snapshot")}
    routes[f"/brands/{BID}/visibility/timeseries"] = {"data": {
        "brand": {"series": [{"date": "2026-12-01", "score": 5}, {"date": "2026-12-08", "score": 9}]},
        "competitors": [{"name": "R", "series": [{"date": "2026-11-24", "score": 1}, {"date": "2026-12-09", "score": 2}]}]}}
    api = FakeAPI(routes)
    out, failed = bl.fetch_official(api, BID, since="2026-12-08")
    assert failed == []
    assert [p["date"] for p in out["timeseries"]["brand"]["series"]] == ["2026-12-08"]
    assert [p["date"] for p in out["timeseries"]["competitors"][0]["series"]] == ["2026-12-09"]
    assert {p.get("time_range") for _, p in api.seen if p} == {bl.window_for("2026-12-08")}
