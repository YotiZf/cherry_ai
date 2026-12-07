from datetime import date
from unittest.mock import Mock
import json
import threading

import pytest

from plugins import cerry_jobs_1 as jobs
import worknow


def test_work_search_ranks_open_postings_and_uses_actual_urls():
    rows = [{"title": "Computational biologist", "url": f"https://careers.example/jobs/{n}"} for n in range(6)]
    rows.append(dict(rows[0], url=rows[0]["url"] + "?utm_source=anotherboard"))
    descriptions = ["Computational biologist at Lab A, Copenhagen. Apply now to study RNA.",
                    "Computational biologist at Lab B, Aarhus. Apply now to study RNA.",
                    "Computational biologist at Lab C, Denmark. Apply now to study RNA.\nDeadline: 2020-03-01",
                    "Computational biologist at Lab D, Copenhagen. This vacancy is closed.",
                    "Generic directory",
                    "Computational biologist at Lab F, Seattle. Apply now to study RNA."]
    def fetch(url):
        return {"content": descriptions[int(url.rsplit("/", 1)[-1])], "url": url}

    def ask(messages):
        prompt = json.loads(messages[-1]["content"])
        assert prompt["role"] == "computational biology" and prompt["location"] == "Denmark"
        result = []
        for page in prompt["pages"]:
            text = page["text"]
            place = "Aarhus" if "Aarhus" in text else "Copenhagen"
            result.append(dict(id=page["id"], title="Computational biologist", employer="",
                               location=place, fit_quote="study RNA", kind="vacancy",
                               evidence="Apply now", score=95 if place == "Aarhus" else 85))
        return json.dumps(result)

    read = Mock(side_effect=fetch)
    report = jobs.search_jobs("computational biology", "Denmark", 5, Mock(return_value=rows), read, ask,
                              lambda m: None, threading.Event())
    assert "Found 2 of 5" in report
    assert report.index(rows[1]["url"]) < report.index(rows[0]["url"])
    assert all(r["url"] not in report for r in rows[2:6])
    assert read.call_count == 6


def test_work_job_search_honors_stop_and_reports_provider_failure():
    stop = threading.Event()
    search = Mock(side_effect=OSError("offline"))
    stop.set()
    with pytest.raises(RuntimeError, match="stopped"):
        jobs.search_jobs("scientist", "", 4, search, None, None, lambda m: None, stop)
    search.assert_not_called()
    stop.clear()
    with pytest.raises(RuntimeError, match="provider"):
        jobs.search_jobs("scientist", "", 4, search, None, None, lambda m: None, stop)


def test_work_search_uses_structured_deadlines_and_keeps_already_assessed_matches():
    rows = [{"url": f"https://careers.example/jobs/{n}", "title": f"Scientist {n}"} for n in range(6)]

    def fetch(url):
        i = int(url.rsplit("/", 1)[1])
        posting = {"@type": "JobPosting", "title": f"Scientist {i}", "description": "Work on RNA. Apply now."}
        if i == 0:
            posting["validThrough"] = "2020-03-01"
        script = '<script type="application/ld+json">' + json.dumps(posting) + "</script>"
        return {"url": url, "content": "", "job_posting": jobs.jobposting_text(script)}

    first = dict(id=0, title="Scientist 1", fit_quote="Work on RNA", evidence="Apply now",
                 score=90, kind="vacancy")
    ask = Mock(side_effect=[json.dumps([first]), TimeoutError("provider timeout")])
    answer = jobs.search_jobs("scientist", "", 5, Mock(return_value=rows), fetch, ask,
                              lambda _: None, threading.Event())
    assert "Found 1 of 5" in answer and rows[1]["url"] in answer
    assert "Scientist 0" not in ask.call_args_list[0].args[0][-1]["content"]
    assert "could not assess 1 posting" in answer


@pytest.mark.parametrize(("count", "expected"), [(2, 2), (5, 3)])
def test_worknow_job_shortlist(tmp_path, count, expected):
    task = f"look for a job in computational biology in denmakr and give me the top {count} jobs"
    urls = [f"https://lab.example/jobs/{n}" for n in range(3)]
    search = Mock(return_value=[{"url": url, "title": f"Computational Biologist {n}"}
                                for n, url in enumerate(urls)])

    def fetch(url):
        n = urls.index(url)
        return {"url": url, "content": f"Computational Biologist {n} in Denmark. Apply now. Study RNA."}

    def ask(messages):
        if messages[-1]["content"] == task:
            return json.dumps({"tool": "search_jobs", "role": "computational biology", "location": "Denmark",
                               "limit": count})
        pages = json.loads(messages[-1]["content"])["pages"]
        return json.dumps([dict(id=p["id"], title=p["text"].split(" in Denmark")[0],
                                score=80+p["id"], kind="vacancy", location="Denmark",
                                evidence="Apply now", fit_quote="Study RNA") for p in pages])

    answer = worknow.execute(task, {"project": tmp_path}, ask, search, fetch, lambda _: None,
                             tmp_path / "backups", False, threading.Event())
    assert f"Found {expected} of {count}" in answer
    assert answer.count("[Job posting]") == expected
    assert [url for url in reversed(urls) if url in answer] == list(reversed(urls))[:expected]
    assert answer.index(urls[2]) < answer.index(urls[1])
    assert not list(tmp_path.iterdir())


def test_worknow_local_only_cannot_search_jobs(tmp_path):
    responses = [json.dumps({"tool": "search_jobs", "role": "biologist"}),
                 json.dumps({"tool": "finish", "answer": "The search requires web access."})]
    search, fetch = Mock(), Mock()
    answer = worknow.execute("Find jobs", {"project": tmp_path}, Mock(side_effect=responses),
                             search, fetch, lambda _: None, tmp_path / "backups", True, threading.Event())
    assert "web access" in answer
    search.assert_not_called()
    fetch.assert_not_called()


def hunter(tmp_path):
    h = jobs.Hunter(Mock(), {"DATA_DIR": str(tmp_path)})
    h.cfg["jobs_root"] = str(tmp_path / "output")
    return h


def test_listing_deadline_and_evidence():
    today = date(2026, 11, 30)
    assert jobs.check_vacancy("20 Postdoc jobs in Computational Biology", "", {}) == "listing"
    assert jobs.check_vacancy("Scientist", "Deadline: 2026-11-29", {}, today) == "closed"
    a = {"kind": "vacancy", "evidence": "We are hiring a scientist"}
    assert jobs.check_vacancy("Scientist", "Deadline: 2026-11-30\n" + a["evidence"], a, today) == "open posting"
    assert jobs.check_vacancy("Scientist", "Consent required", a) == "needs verification"
    assert jobs.check_vacancy("Scientist", "No longer accepting applications", a) == "closed"
    multiple = '<script type="application/ld+json">[{"@type":"JobPosting","title":"A"},' \
               '{"@type":"JobPosting","title":"B"}]</script>'
    assert jobs.check_vacancy("Careers", jobs.page_text(multiple), {}) == "listing"
    html = '<a href="/ad/lab/2026/scientist/1234">Scientist opening</a>'
    # Academic Positions uses /ad/employer/year/title/id.
    assert list(jobs.vacancy_links(html, "https://academicpositions.com/jobs")) == [
        "https://academicpositions.com/ad/lab/2026/scientist/1234"]


def test_identity_and_retry_legacy(tmp_path):
    h = hunter(tmp_path)
    row = jobs.candidate(source="Board", title="Scientist", employer="Lab", url="https://lab.org/jobs?id=1")
    h.jobs = [dict(row, id="legacy", status="skipped", why="no readable description")]
    h.save_db()
    h = hunter(tmp_path)
    assert h.jobs[0]["status"] == "unreadable"
    candidates = h.dedupe([row, dict(row, url="https://lab.org/jobs?id=2"),
                           dict(row, url="https://lab.org/jobs?id=2&utm_source=copy")])
    assert len(candidates) == 2
    assert candidates[0]["id"] == "legacy"
    en = dict(title="Bioinformatician neoantigen peptide-based cancer vaccines", location="Rotterdam",
              employer="Erasmus MC")
    nl = dict(en, title="Bioinformaticus neoantigeen-gebaseerde kankervaccins", employer="Erasmus MC Academie")
    assert jobs.possible_duplicate(en, nl)
    assert not jobs.possible_duplicate(en, dict(nl, location="Amsterdam"))


def test_continue_queries_after_failure_and_restart(tmp_path, monkeypatch):
    h = hunter(tmp_path)
    h.web = Mock()
    h.cfg.update(sources={"linkedin": True}, jobspy_calls=1)
    plan = {"terms": ["biology", "genomics"], "countries": ["Switzerland", "Germany"]}
    run = {"plan": plan, "tasks": [{"query": q} for q in h.search_tasks(plan)], "pending": []}
    h.runs["search"] = run
    search = Mock(side_effect=[jobs.JobError("board unavailable"), [], [], [], []])
    monkeypatch.setattr(jobs, "search_jobspy", search)
    h.collect(run)
    assert [t.get("outcome") for t in run["tasks"]] == ["failed", None, None, None]
    h = hunter(tmp_path)
    h.cfg["jobspy_calls"] = 1
    run = h.runs["search"]
    for _ in range(4):
        h.collect(run)
    assert all(t["outcome"] == "no matches" for t in run["tasks"])
    assert search.call_count == 5


def test_search_reviews_before_drafting_and_keeps_each_assessment(tmp_path):
    h = hunter(tmp_path)
    h.cfg["tailor"] = True  # Legacy preference
    h.tailor = Mock()
    h.verify = Mock(return_value=("open posting", {}))
    h.analyse = Mock(return_value={"score": 85, "languages_required": [], "criteria_result": "met"})
    row = jobs.candidate(url="https://lab.org/jobs/45", title="Scientist", country="Germany",
                         description="This is the posting. " * 40)
    plan = {"run_id": "first", "countries": ["Germany"], "strict": True}
    rows = h.dedupe([row])
    assert h.evaluate(rows, {}, "", plan) == 1
    h.tailor.assert_not_called()
    rec = h.jobs[0]
    h.analyse.return_value = {"score": 90, "languages_required": [], "criteria_result": "unmet",
                              "criteria_reason": "Academic position"}
    assert h.evaluate(rows, {}, "", dict(plan, run_id="second")) == 0
    assert rec["matches"]["first"]["status"] == "saved"
    assert rec["matches"]["second"]["status"] == "excluded"


def test_worker_continues_saved_search_and_repairs_unreadable(tmp_path, monkeypatch):
    h = hunter(tmp_path)
    h.cfg.update(sources={"linkedin": True}, max_jobs=1, max_candidates=1)
    plan = dict(terms=["Scientist"], countries=["Germany"], note="Scientist in Germany", must=[], avoid=[])
    h.make_plan = Mock(return_value=plan)
    h.ensure_profile = Mock(return_value=({}, "CV"))
    h.verify = Mock(return_value=("open posting", {}))
    h.analyse = Mock(return_value={"score": 81, "languages_required": []})
    rows = [jobs.candidate(url=f"https://lab.example/job/{n}", source="LinkedIn", title=f"Scientist {n}",
                           country="Germany", description="We are hiring a scientist. " * 40) for n in range(3)]
    rows[-1]["description"] = ""
    search = Mock(return_value=rows)
    web = Mock()
    web.page.return_value = ""
    monkeypatch.setattr(jobs, "Web", Mock(return_value=web))
    monkeypatch.setattr(jobs, "search_jobspy", search)
    h.worker("find a scientist job", None)
    run = h.runs[h.active_run]
    assert len(run["pending"]) == 2
    h.worker("__continue__", None)
    h.worker("__continue__", None)
    assert not run["pending"]
    search.assert_called_once()
    broken = h.jobs[-1]
    assert broken["status"] == "unreadable"
    h.retry_candidate = dict(rows[-1], manual_text="Applications are open for this scientist role. " * 12)
    h.retry_run = h.active_run
    h.worker("__retry__", None)
    assert len(h.jobs) == 3 and broken["status"] == "saved"
    assert "Applications are open" in (h.cache / (broken["id"] + ".txt")).read_text()
