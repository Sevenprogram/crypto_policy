"""离线验收。所有数据库、模型与网络操作均隔离。"""

import html
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from datetime import datetime, timedelta

import httpx
from fastapi.testclient import TestClient
from openpyxl import load_workbook

import config
import db
import events
import evidence
import export_xlsx
import newsflash
import pipeline
import research
import weekly
import worker
from analyze import prefilter
from collectors.api import bybit_article_url
from collectors.browser import Browser
from collectors.common import Blocked, item

QUOTE = "This campaign is open only to residents of Ukraine."
URL = "https://www.binance.com/uk-UA/activity/sample"


class Monitor(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "db.sqlite"
        self.enterContext(patch.object(db, "DB_PATH", path))
        self.enterContext(
            patch.multiple(
                config,
                DB_PATH=path,
                TERMS_FILE=path.with_suffix(".json"),
                EXPORT_DIR=path.parent / "exports",
                OMP_ENABLED=False,
                GLOBAL_SAMPLE=8,
                LOOKBACK_DAYS=10,
            )
        )
        db.init()
        today = datetime.now(events.BJ).date()
        self.week = today - timedelta(days=today.weekday())
        self.p = dict(
            is_campaign=1,
            is_futures=1,
            featured=True,
            name_cn="测试活动",
            mechanism="首单",
            period="第25期",
            doc_id=1,
            part="event",
            region_quote=QUOTE,
            basis="居住地",
            explanation="仅乌克兰居民",
            ru_ok="no",
            ua_ok="yes",
            region_scope="ua_only",
            status="已核实",
        )
        self.raw = item(
            "Binance",
            "telegram",
            "sample",
            "Trading rewards Ukraine",
            "https://t.me/Binance_UA_official/123",
            db.now_iso(),
            text=QUOTE,
            extra={"channel": "Binance_UA_official", "links": [URL]},
        )
        with db.conn() as c:
            db.upsert_item(c, self.raw)
            events.document(
                c, 1, self.raw["url"], db.raw_body(c.execute("SELECT * FROM items").fetchone()), "source"
            )

    def client(self):
        import app

        return self.enterContext(TestClient(app.app))

    def test_dashboard_opens_without_an_app_account(self):
        client = self.client()
        self.assertEqual(client.get("/", follow_redirects=False).status_code, 200)
        self.assertEqual(client.get("/healthz").json(), {"ok": True})
        self.assertEqual(client.get("/login").status_code, 404)
        self.assertEqual(client.post("/logout").status_code, 404)

    def test_scopes(self):
        for scope, country in [
            ("ru_only", "Russia"),
            ("ua_only", "Ukraine"),
            ("ru_ua", "Russia and Ukraine"),
        ]:
            q = QUOTE.replace("Ukraine", country)
            ru, ua = events.ELIGIBLE[scope]
            p = self.p | dict(region_quote=q, ru_ok=ru, ua_ok=ua, region_scope=scope)
            self.assertEqual(
                events.judge(p, "Binance", [dict(id=1, url=URL, body=q, kind="official")])[0], "confirmed"
            )

    def test_long_page_prioritizes_event_over_early_ukrainian_task(self):
        task = "Це завдання доступне лише новим користувачам з України."
        rule = "Ця промоакція доступна лише для користувачів з України."
        body = task + "\n" + "x" * 8000 + "\n" + rule + "\n" + "z" * 6000
        doc = dict(id=1, item_id=1, url=URL, kind="official", body=body)
        text = research.payload(research.candidates()[0], [doc])["docs"][0]["body"]
        self.assertIn(rule, text)
        self.assertLess(len(text), 4300)
        p = self.p | dict(region_quote=rule)
        self.assertEqual(events.judge(p, "Binance", [doc])[0], "confirmed")
        self.assertNotEqual(events.judge(p | dict(region_quote=task), "Binance", [doc])[0], "confirmed")
        multi = doc | dict(body=rule[:-1] + " та Польщі.")
        self.assertEqual(events.judge(p, "Binance", [multi])[0], "pending")

    def test_ambiguous_and_conflicts(self):
        with db.conn() as c:
            docs = events.docs(c, [1])
        for change in [
            dict(region_quote=""),
            dict(region_scope="cis"),
            dict(region_scope="ca_ua"),
            dict(ru_ok="yes"),
            dict(doc_id=2),
            dict(part="unknown"),
            dict(basis=""),
            dict(conflict=True),
            dict(part="task"),
        ]:
            self.assertNotEqual(events.judge(self.p | change, "Binance", docs)[0], "confirmed")
        self.assertEqual(events.judge(self.p | {"part": "task"}, "Binance", docs)[0], "task")
        for body in [
            QUOTE[:-1] + " and Poland.",
            "Not true: " + QUOTE,
            "Ексклюзивно для української аудиторії.",
        ]:
            self.assertNotEqual(events.judge(self.p, "Binance", [docs[0] | {"body": body}])[0], "confirmed")

    def test_official(self):
        self.assertTrue(evidence.official("Binance", URL))
        self.assertTrue(evidence.official("Bybit", "https://i.bybit.com/art9cb5dc34dd1d"))
        for url in (
            "https://t.me/someone/12",
            "https://binance.com.example.com/test",
            "https://example.com/",
            "http://www.binance.com/x",
        ):
            self.assertFalse(evidence.official("Binance", url))

    def test_static_public_rules_decode_bytes_and_skip_browser(self):
        html_doc = f"<p>Eligibility: {QUOTE}</p><p>Умови участі: обов’язкова реєстрація.</p>"
        client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, text=html_doc)))
        with patch("evidence.httpx.Client", return_value=client), patch("collectors.browser.Browser") as br:
            final, body, _, method = evidence.read_research("Binance", URL)
        self.assertEqual((final, method), (URL, "http"))
        self.assertIn(QUOTE, body)
        self.assertIn("Умови", body)
        br.assert_not_called()

    def test_no_browser_on_denial_or_external_redirect(self):
        for status in (301, 401, 403, 451):
            def reply(request):
                self.assertEqual(str(request.url), URL)
                return httpx.Response(status, headers={"Location": "https://elsewhere.example/rules"})

            client = httpx.Client(transport=httpx.MockTransport(reply))
            with (
                patch.object(config, "USE_BROWSER", True),
                patch("evidence.httpx.Client", return_value=client),
                patch("collectors.browser.Browser") as br,
            ):
                with self.assertRaises(Blocked):
                    evidence.read_research("Binance", URL)
                br.assert_not_called()

    def test_browser_waits_for_late_rules_and_rechecks_host(self):
        pg = MagicMock()
        pg.url = URL
        pg.locator.return_value.evaluate.side_effect = lambda *a, **kw: (
            "Положення " * 10 + (QUOTE if pg.mouse.wheel.call_count else "")
        )
        br = Browser()
        with patch.object(br, "_open", return_value=pg):
            self.assertIn(QUOTE, br.read_rules("Binance", URL)[1])
            pg.mouse.wheel.side_effect = lambda *args: setattr(pg, "url", "https://example.org/foreign")
            with self.assertRaises(Blocked):
                br.read_rules("Binance", URL)
        self.assertEqual(pg.close.call_count, 2)

    def test_russian_bybit_catalog_is_a_lead_not_proof(self):
        url = "https://announcements.bybit.com/ru-RU/article/example/"
        self.assertEqual(bybit_article_url("/article/example/", "ru-RU"), url)
        self.assertEqual(bybit_article_url(url, "ru-RU"), url)
        row = dict(source="html", exchange="Bybit", lang="ru", title="Ваш прогноз", text="", extra="{}")
        self.assertEqual(prefilter(row), "region")
        self.assertNotEqual(prefilter(row | {"lang": "en"}), "region")
        self.assertEqual(prefilter(row | {"title": "Обслуживание"}), "skip")

    def test_rule_reader_uses_browser_for_dynamic_terms(self):
        static = (URL, "A" * 100, [])
        with (
            patch.object(config, "USE_BROWSER", True),
            patch("evidence.read", return_value=static),
            patch("collectors.browser.Browser") as browser_cls,
        ):
            browser = browser_cls.return_value.__enter__.return_value
            browser.read_rules.return_value = (
                URL, "Eligibility: only residents of Ukraine may participate." + " x" * 50, []
            )
            result = evidence.read_research("Binance", URL)
        self.assertEqual(result[3], "browser")
        self.assertIn("only residents of Ukraine", result[1])
        browser.read_rules.assert_called_once_with("Binance", URL)

    def test_rule_reader_does_not_browser_foreign_url(self):
        with (
            patch.object(config, "USE_BROWSER", True),
            patch("evidence.read", side_effect=ValueError("no")),
            patch("collectors.browser.Browser") as browser_cls,
        ):
            with self.assertRaises(ValueError):
                evidence.read_research("Binance", "https://example.com/rules")
            browser_cls.assert_not_called()

    def test_local_language_and_kyc(self):
        for text, scope in [
            ("В акции могут участвовать только жители России.", "ru_only"),
            ("Участь в акції можуть брати лише користувачі з України.", "ua_only"),
            ("本活动仅对认证地区为俄罗斯或乌克兰的用户开放。", "ru_ua"),
            ("仅限居住在乌克兰的用户报名。", "ua_only"),
        ]:
            ru, ua = events.ELIGIBLE[scope]
            p = self.p | dict(region_quote=text, region_scope=scope, ru_ok=ru, ua_ok=ua)
            doc = dict(id=1, url=URL, body=text, kind="official")
            self.assertEqual(events.judge(p, "Binance", [doc])[0], "confirmed", text)
            self.assertEqual(events.judge(p, "Binance", [doc | {"body": "误传：" + text}], True)[0], "pending")

    def test_historical_terms_are_read_only(self):
        client = self.client()
        before = config.load_terms()["Binance"].get("region", "")
        for _ in range(2):
            response = client.post("/terms", data={"region_Binance": "测试新条款"})
            self.assertIn("测试新条款", response.text)
        history = client.get("/terms?version=1")
        self.assertIn(before, html.unescape(history.text))
        self.assertNotIn("测试新条款", history.text)
        self.assertNotIn("保存全部", history.text)
        self.assertEqual(client.get("/terms?version=2").status_code, 404)

    def test_prefilter(self):
        self.assertEqual(
            prefilter(dict(title="Following a revision", source="api", extra="{}", text="risk limit")), "skip"
        )
        self.assertNotEqual(
            prefilter(dict(title="Spot trading competition", source="api", extra="{}", text="reward")),
            "futures",
        )
        # 社群抽奖常没有 campaign 等英文关键词，但要进入俄乌定向调查。
        post = dict(
            title="", source="telegram", extra='{"channel":"bybitukrainiannews"}',
            text=("Ставте хештег #Bybit_fun і діліться емоціями. "
                  "Випадковим чином оберемо 2 переможців, які отримають по 10 USDT."),
        )
        self.assertEqual(prefilter(post), "region")

    def test_new_prefilter_rules_reopen_old_skips(self):
        post = item(
            "Bybit", "telegram", "old-skip", "Bybit_fun",
            "https://t.me/bybitukrainiannews/999", db.now_iso(),
            text=("Ставте хештег #Bybit_fun і діліться емоціями. "
                  "Випадковим чином оберемо 2 переможців, які отримають по 10 USDT."),
            extra={"channel": "bybitukrainiannews"},
        )
        with db.conn() as c:
            item_id = db.upsert_item(c, post)
            c.execute("UPDATE items SET prefilter='skip' WHERE id=?", (item_id,))
        found = research.candidates(regional_only=True)
        result = next(r for r in found if r["id"] == item_id)
        self.assertEqual(result["prefilter"], "region")

    def test_idempotent_migration_and_contradiction(self):
        with db.conn() as c:
            c.execute("DELETE FROM migrations")
            db.save_campaign(c, 1, self.p | {"ru_ok": "yes"}, "rules")
        db.init()
        db.init()
        with db.conn() as c:
            self.assertEqual([x["state"] for x in events.rows(c)], ["pending"])
            self.assertEqual(c.execute("SELECT analyzed FROM items").fetchone()[0], 0)

    def test_changed_original_with_manual_lock(self):
        with db.conn() as c:
            events.save(c, [1], self.p, "manual")
            self.assertEqual(events.rows(c)[0]["state"], "confirmed")
            db.upsert_item(c, self.raw | dict(text="All users can participate."))
            events.save(c, [1], self.p | dict(name_cn="覆盖"), "model", 1)
            record = events.rows(c)[0]
            self.assertEqual((record["state"], record["name_cn"]), ("pending", "测试活动"))
            self.assertEqual(c.execute("SELECT count(*) FROM documents").fetchone()[0], 2)

    def test_superseded_rules_cannot_confirm(self):
        with db.conn() as c:
            events.document(c, 1, URL, QUOTE, "official")
            db.upsert_item(c, self.raw | dict(extra={"links": [URL + "/new"]}))
            self.assertEqual(
                events.judge(self.p | dict(doc_id=2), "Binance", events.docs(c, [1]))[0], "pending"
            )

    def test_redirect_retires_old_proof(self):
        with db.conn() as c:
            proof = events.document(c, 1, URL, QUOTE, "official")
            events.save(c, [1], self.p | dict(doc_id=proof), "model")
        with patch(
            "evidence.read_research",
            return_value=(URL + "/changed", "No location restriction.", [], "http"),
        ):
            research.revisit([])
        with db.conn() as c:
            self.assertEqual(events.rows(c)[0]["state"], "pending")
            self.assertNotIn(proof, [d["id"] for d in events.docs(c, [1])])
            self.assertEqual(c.execute("SELECT body FROM documents WHERE id=?", (proof,)).fetchone()[0], QUOTE)
        self.assertIn("历史材料", self.client().get("/item/1").text)

    def test_withdrawn_source_not_reactivated_by_analysis(self):
        with db.conn() as c:
            db.upsert_item(c, self.raw | dict(url=URL))
            doc = events.docs(c, [1])[0]
            events.save(c, [1], self.p | dict(doc_id=doc["id"]), "model")
        with patch("evidence.read", return_value=(URL, "Worldwide.", [])):
            research.revisit([])
        with db.conn() as c:
            self.assertIsNone(events.source_document(c, c.execute("SELECT * FROM items").fetchone()))
            self.assertEqual([d["body"] for d in events.docs(c, [1])], ["Worldwide."])

    def test_dates(self):
        self.assertEqual(events.phase({"start_at": "2026-01-01"}), "时间待核实")
        self.assertEqual(
            events.phase({"end_at": "2026-01-01"}, datetime(2026, 1, 2, tzinfo=events.BJ)), "已结束"
        )
        self.assertEqual(str(events.day("2026-12-13T16:00:00Z")), "2026-12-14")

    def test_independent_discovery(self):
        with (
            patch("collectors.telegram.channel", return_value=[self.raw | dict(source_key="discovered")]),
            patch("collectors.api.bybit", return_value=[]),
            patch("collectors.api.kucoin", return_value=[]),
            patch("research.ask", return_value={"read": [0, 999]}),
        ):
            research.discover([])
        self.assertIn(2, [r["id"] for r in research.candidates(regional_only=True)])

    def test_search_ingests_real_body_not_snippets(self):
        body = "Official page\n" + "Lorem ipsum " * 10
        plan = {"status": "ok", "leads": [
            {"exchange": "Binance", "url": URL, "evidence": QUOTE},
            {"exchange": "Binance", "url": URL + "?utm_medium=ad"},
            {"exchange": "Bybit", "url": URL},
            {"exchange": "OKX", "url": "https://okx.com.example.org/news"},
            {"exchange": "Binance", "url": "https://t.me/unknown/1"},
        ]}
        log = []
        with patch("research.ask", return_value=plan) as ask, patch(
            "evidence.read_research", return_value=(URL, body, [], "http")) as read:
            research.search_web(log)
            read.assert_called_once_with("Binance", URL)
            self.assertTrue(ask.call_args.kwargs["search"])
            self.assertNotIn("https://", ask.call_args.args[1])
            research.search_web(log)
        self.assertEqual([l["new"] for l in log], [1, 0])
        hits = [r for r in research.candidates(regional_only=True) if r["source"] == "web_search"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["text"], body)
        self.assertEqual(prefilter(hits[0]), "skip")
        self.assertEqual(hits[0]["prefilter"], "region")
        with db.conn() as c:
            self.assertFalse(events.rows(c))

    def test_failed_search_never_accepts_invented_links(self):
        with (patch("research.available", return_value=True), patch("research.analysis_url", return_value="https://example.org"),
              patch.object(config, "OMP_DAILY_LIMIT", 1), patch("evidence.read_research") as read,
              patch("research.invoke", return_value=({"status": "ok", "leads": [{"exchange":"Binance", "url":URL}]},
                                                     {"searches":1,"search_errors":1})) as model):
            log = []
            research.search_web(log)
            research.search_web(log)
            model.assert_called_once()
            read.assert_not_called()
            self.assertEqual(log[0]["status"], "未完成")

    def test_release_respects_long_running_session(self):
        client = self.client()
        with db.conn() as c:
            for offset in ("-15 minutes", "-40 minutes"):
                c.execute("INSERT INTO omp_calls(started,day,status) VALUES(datetime('now',?),date('now'),'started')", (offset,))
        for i in (1, 2):
            self.assertEqual(client.post(f"/calls/{i}/release").status_code, 200)
        with db.conn() as c:
            self.assertEqual([r[0] for r in c.execute("SELECT status FROM omp_calls ORDER BY id")], ["started", "released"])

    def test_model_batch_and_reporting(self):
        row = research.candidates()[0]
        result = dict(groups=[self.p | dict(ids=[1], kind="futures", strategy="比较两种激励机制")])
        with patch("research.ask", return_value=result) as ask:
            research.batch([row], [])
            research.batch([row], [])
            ask.assert_called_once()
        self.assertFalse(research.candidates())
        groups = events.snapshot(self.week)
        self.assertEqual(len(groups["confirmed"]), 1)
        self.assertEqual(groups["confirmed"][0]["revision"], 1)
        wb = load_workbook(export_xlsx.build(self.week))
        self.assertEqual(len(wb.sheetnames), 4)
        self.assertEqual(wb.worksheets[1]["R2"].value, 1)
        wb.close()
        with db.conn() as c:
            newsflash._store(c, {"id": 90, "title": "俄罗斯新闻绝不入模型"}, "feed")
        rid = weekly.generate(self.week)
        r, f = weekly.load(rid)
        self.assertNotIn("俄罗斯新闻", r["markdown"])
        self.assertIn(QUOTE, r["markdown"])
        self.assertEqual(len([a for a in f if a["status"] == "verified"]), 1)
        client = self.client()
        for uri in [
            "/",
            "/activities?only=ruua",
            "/runs",
            "/item/1",
            "/newsflash",
            "/reports",
            f"/reports/{rid}",
            f"/reports/{rid}/excel",
        ]:
            self.assertEqual(client.get(uri).status_code, 200)

    def test_payload_deduplicates_only_matching_source_text(self):
        row = research.candidates()[0]
        row.update(title="活动", text="活动\n限时奖励", detail="活动\n限时奖励")
        doc = dict(id=1, kind="source", item_id=row["id"], body=db.raw_body(row))
        other = doc | {"id": 2, "kind": "official"}
        earlier = doc | {"id": 3, "body": "旧版资格原文"}
        sent = research.payload(row, [doc, other, earlier])["docs"]
        self.assertEqual([d["body"] for d in sent], [row["text"], db.raw_body(row), earlier["body"]])

    def test_reject_wrong_documents(self):
        row = research.candidates()[0]
        g = dict(ids=[1], kind="other", name_cn="test")
        for groups in ([g, g], [], [g | {"ids": [2]}], [g | {"doc_id": 100}]):
            with self.assertRaises(ValueError):
                research.validate({"groups": groups}, [row], [])

    def test_no_legacy_route_and_cache_separation(self):
        env = {"OPENAI_BASE_URL": "", "OPENAI_API_KEY": "dummy", "A1_API_KEY": "old"}
        with (
            patch.dict(os.environ, env), patch.object(config, "OMP_ENABLED", True),
            patch.object(config, "OMP_DAILY_LIMIT", 2), patch("research.shutil.which", return_value="omp"),
            patch("research.invoke", return_value=({"ok": True}, {})) as invoke,
        ):
            self.assertFalse(research.available())
            marks = set()
            for host in ("alpha.example.org", "beta.example.org"):
                os.environ["OPENAI_BASE_URL"] = f"https://{host}/v1"
                self.assertTrue(research.available())
                marks.add(research.fingerprint({"id": 1}))
                research.ask("test", "same")
            self.assertEqual(len(marks), 2)
            self.assertEqual(invoke.call_count, 2)
            os.environ["OPENAI_API_KEY"] = ""
            self.assertFalse(research.available())

    def test_timed_out_call_is_held_without_another_charge(self):
        with (
            patch.dict(os.environ, OPENAI_BASE_URL="https://example.org/v1"),
            patch("research.available", return_value=True),
            patch.object(config, "OMP_DAILY_LIMIT", 3),
            patch("research.invoke", side_effect=TimeoutError("not logged")) as invoke,
        ):
            for _ in range(2):
                with self.assertRaises(research.HeldRequest):
                    research.ask("test", "example")
            invoke.assert_called_once()
        with db.conn() as c:
            self.assertEqual(tuple(c.execute("SELECT status,error FROM omp_calls").fetchone()),
                             ("unknown", "TimeoutError"))

    def test_cost_limit_and_cached_response(self):
        with (
            patch("research.available", return_value=True),
            patch.dict(os.environ, OPENAI_API_KEY="dummy", OPENAI_BASE_URL="https://example.org/v1"),
            patch.object(config, "OMP_DAILY_LIMIT", 1),
            patch("research.invoke", return_value=({"ok": True}, {})) as invoke,
        ):
            for _ in range(2):
                self.assertTrue(research.ask("test", "a")["ok"])
            with self.assertRaises(RuntimeError):
                research.ask("test", "b")
            invoke.assert_called_once()

    def test_only_analyze_is_offline_for_sources(self):
        with (
            patch("pipeline.collect") as collect,
            patch("newsflash.sync") as sync,
            patch("research.follow") as follow,
        ):
            pipeline.run(skip_collect=True)
            collect.assert_not_called()
            sync.assert_not_called()
            follow.assert_not_called()

    def test_news_update_and_backfill(self):
        with db.conn() as c:
            newsflash._meta_set(c, "ai_enabled", 1)
            for i in (5, 4):
                newsflash._store(c, {"id": i, "title": "俄罗斯"}, "keyword")
            c.execute("UPDATE newsflashes SET ai_summary='旧',ai_analyzed=1")
        pages = [
            {"data": [{"id": 5, "title": "波兰"}, {"id": 4, "title": "俄罗斯"}]},
            {"data": [{"id": 3, "title": "乌克兰"}]},
        ]
        with (
            patch.object(config, "NEWSFLASH_PAGE_SIZE", 2),
            patch("newsflash._get", side_effect=pages),
            patch("time.sleep"),
        ):
            self.assertEqual(newsflash._pull_feed(None), (3, 1, 1))
        self.assertFalse(newsflash.ai_enabled())
        with db.conn() as c:
            self.assertEqual(
                tuple(
                    c.execute(
                        "SELECT tags,ai_summary,ai_analyzed,origin FROM newsflashes WHERE id=5"
                    ).fetchone()
                ),
                ("波兰", None, 0, "feed"),
            )
        client = self.client()
        for route in ("/newsflash/ai-toggle", "/newsflash/analyze"):
            self.assertEqual(client.post(route).status_code, 404)

    def test_jobs_and_backup(self):
        self.assertTrue(worker.enqueue("news"))
        self.assertFalse(worker.enqueue("news"))
        job = worker.claim("news")
        self.assertIsNone(worker.claim("news"))
        worker.enqueue("weekly", {"week": str(self.week)})
        self.assertTrue(worker.step("reports"))
        with db.conn() as c:
            c.execute("UPDATE jobs SET heartbeat='2020-01-01' WHERE role='news'")
        self.assertNotEqual(job["owner"], worker.claim("news")["owner"])
        self.assertTrue((config.DB_PATH.parent / "backups" / worker.backup()).exists())

    def test_link_selection_and_rule_revision(self):
        row = research.candidates()[0]
        reply = dict(groups=[self.p | dict(ids=[1], kind="other", doc_id=2)])
        with (
            patch("research.ask", side_effect=[{"read": [0, 99]}, reply]),
            patch("evidence.read", return_value=(URL, QUOTE, [])) as read,
        ):
            research.batch([row], [], online=True)
            read.assert_called_once_with("Binance", URL)
        self.assertEqual(len(events.snapshot(self.week)["confirmed"]), 1)
        with patch("evidence.read", return_value=(URL, "Worldwide.", [])):
            research.revisit([])
        self.assertFalse(events.snapshot(self.week)["confirmed"])

    def test_duplicate_click_and_manual_save(self):
        client = self.client()
        data = self.p | {"is_campaign": "1", "is_futures": "1", "featured": "1"}
        self.assertEqual(client.post("/item/1", data=data).status_code, 200)
        self.assertEqual(client.post("/item/1", data=data).status_code, 409)
        self.assertEqual(client.post("/item/1", data=data | {"event": 1, "revision": 0}).status_code, 409)
        self.assertEqual(len(events.snapshot(self.week)["confirmed"]), 1)

    def test_manually_regroup(self):
        with db.conn() as c:
            db.upsert_item(c, self.raw | dict(source_key="second"))
            events.save(c, [1], self.p, "manual")
            events.save(c, [2], self.p, "manual")
            events.regroup(c, 1, 1, other=2)
            self.assertEqual(len(events.rows(c)), 1)
            self.assertEqual(events.rows(c)[0]["state"], "pending")
            events.regroup(c, 1, 2, detach=2)
            self.assertEqual(len(events.rows(c)), 2)

    def test_cross_batch_reminder(self):
        with db.conn() as c:
            events.save(c, [1], self.p, "model")
            db.upsert_item(c, self.raw | dict(source_key="second", text="Reminder"))
        row = research.candidates([2])[0]
        reply = dict(
            groups=[dict(ids=[2], name_cn="提醒", kind="other", period="第25期", part="event", existing=1)]
        )
        with patch("research.ask", return_value=reply):
            research.batch([row], [])
        self.assertEqual(len(events.snapshot(self.week)["confirmed"]), 1)
        with db.conn() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM event_items").fetchone()[0], 2)
        reply["groups"][0]["period"] = "第26期"
        with db.conn() as c:
            db.upsert_item(c, self.raw | dict(source_key="second", text="Reminder: new round #26"))
        row = research.candidates([2])[0]
        with patch("research.ask", return_value=reply), self.assertRaises(ValueError):
            research.batch([row], [])

    def test_no_global_samples_required(self):
        with patch.object(config, "GLOBAL_SAMPLE", 0):
            with db.conn() as c:
                events.save(c, [1], self.p, "manual")
            rid = weekly.generate(self.week)
            r, _ = weekly.load(rid)
            self.assertNotIn("## 全球合约精选", r["markdown"])
            self.assertIn("1 场", r["markdown"])

    def test_versioned_report(self):
        with db.conn() as c:
            events.save(c, [1], self.p, "manual")
        rid = weekly.generate(self.week)
        with db.conn() as c:
            events.invalidate(c, 1, "更新")
        self.assertFalse(events.snapshot(self.week)["confirmed"])
        self.assertIn(QUOTE, weekly.load(rid)[0]["markdown"])
