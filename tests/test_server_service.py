import time
from pathlib import Path

import pytest

from server import source_validator_server as server
from validator import net_guard


@pytest.fixture(autouse=True)
def _offline_public_dns(monkeypatch) -> None:
    """The server's SSRF gate resolves source hosts; keep these pipeline tests offline and deterministic."""

    monkeypatch.setattr(net_guard, "default_resolver", lambda host: ["93.184.216.34"])


def _source(url: str, name: str = "Example") -> dict:
    return {
        "bookSourceName": name,
        "bookSourceUrl": url,
        "searchUrl": "/search?q={{key}}",
        "ruleSearch": {"bookList": "//book", "name": "//title"},
    }


def _full_detail() -> dict:
    return {
        "stages": {"search": True, "detail": True, "toc": True, "content": True},
        "detailBookName": "Example book",
        "tocUniqueChapterCount": 2,
        "contentPreviewChars": 80,
        "sampleBookUrl": "https://example.com/book/1",
    }


def test_canonical_key_groups_url_variants() -> None:
    first = _source("HTTPS://Example.com:443/path/?b=2&a=1")
    second = _source("https://example.com/path?a=1&b=2")

    assert server.canonical_source_key(first) == server.canonical_source_key(second)
    groups = server.prepare_source_groups([first, second])
    assert len(groups) == 1
    assert groups[0]["duplicate_count"] == 1
    assert len(groups[0]["variants"]) == 2


def test_job_store_closes_sqlite_connections(tmp_path: Path) -> None:
    database = tmp_path / "jobs.sqlite3"
    store = server.JobStore(database)
    store.create_job("job", server.prepare_source_groups([_source("https://example.com")]), {}, "test.json")
    assert store.job("job")["source_count"] == 1

    del store
    database.unlink()


def test_service_runs_staged_pipeline_and_persists_result(monkeypatch, tmp_path: Path) -> None:
    calls: list[str] = []

    def fake_quick(url: str, candidates: list[dict]) -> tuple[str, dict, dict]:
        calls.append("quick")
        source = dict(candidates[0])
        return url, {"source": source, "bookUrls": ["https://example.com/book/1"]}, {"pipelineStage": "quick-scan", "stages": {"search": True}}

    def fake_full(url: str, candidates: list[dict], quick_seed: dict | None = None) -> tuple[str, dict, dict]:
        calls.append("full")
        record = dict(candidates[0])
        record["customTag"] = "✅ 完整验证通过（书籍+详情+目录+正文）"
        return url, record, _full_detail()

    monkeypatch.setattr(server.core, "quick_scan_group", fake_quick)
    monkeypatch.setattr(server.core, "validate_group", fake_full)

    settings = server.ServerSettings(
        db_path=tmp_path / "jobs.sqlite3",
        max_workers=2,
        max_jobs=1,
        default_domain_concurrency=2,
    )
    service = server.ValidationService(settings)
    try:
        groups = server.prepare_source_groups(
            [_source("https://example.com", "A"), _source("https://example.com/", "A"), _source("https://other.example", "B")]
        )
        job_id = "staged-job"
        service.store.create_job(job_id, groups, {"rounds": 1, "min_pass_rounds": 1}, "test.json")
        assert service.submit(job_id)

        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            job = service.store.job(job_id)
            if job and job["status"] in {"completed", "failed", "cancelled"}:
                break
            time.sleep(0.02)

        job = service.store.job(job_id)
        assert job is not None
        assert job["status"] == "completed"
        assert job["source_count"] == 2
        assert job["duplicate_count"] == 1
        assert job["passed_count"] == 2
        assert len(service.result(job_id)) == 2
        assert calls.count("quick") == 2
        assert calls.count("full") == 2
        events = service.store.events(job_id)
        assert any(event["stage"] == "completed" for event in events)
    finally:
        service.close()


def test_one_group_has_a_time_limit_and_a_variant_limit(monkeypatch, tmp_path: Path) -> None:
    limits: list[float] = []
    tried: list[int] = []
    monkeypatch.setattr(server.core, "begin_source_validation_deadline", limits.append)
    service = server.ValidationService(server.ServerSettings(db_path=tmp_path / "jobs.sqlite3", allow_private_network=True))

    def handler(source: dict, variants: list[dict]) -> server.StageResult:
        tried.append(len(variants))
        return server.StageResult(False, None, {"failureReason": "toc failed"}, "")

    try:
        for count, expected in ((1, 45.0), (3, 135.0), (30, 180.0)):
            variants = [_source("https://example.com", f"v{number}") for number in range(count)]
            row = {"job_id": "none", "source_json": server.json_dumps(variants[0]), "variants_json": server.json_dumps(variants)}
            result = service._execute_item(row, "full-validation", 45.0, 0, 2, handler)
            assert limits[-1] == expected and result.detail.get("variantsSkipped", 0) == max(0, count - server.MAX_GROUP_VARIANTS)
        assert tried == [1, 3, server.MAX_GROUP_VARIANTS]
    finally:
        service.close()


def test_a_certain_quick_failure_is_not_checked_again(monkeypatch, tmp_path: Path) -> None:
    full: list[str] = []
    monkeypatch.setattr(server.core, "quick_scan_group", lambda url, candidates: (
        url, None, {"failureReason": "no search/explore result", "quickScan": {"final": "slow" not in url}}))
    monkeypatch.setattr(server.core, "validate_group", lambda url, candidates, quick_seed=None: (
        full.append(url), (url, dict(candidates[0]), _full_detail()))[1])
    service = server.ValidationService(server.ServerSettings(db_path=tmp_path / "jobs.sqlite3", max_workers=2, max_jobs=1))
    try:
        groups = server.prepare_source_groups([_source("https://empty.example", "A"), _source("https://slow.example", "B")])
        service.store.create_job("job", groups, {"rounds": 1, "min_pass_rounds": 1}, "test.json")
        assert service.submit("job")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and service.store.job("job")["status"] not in {"completed", "failed", "cancelled"}:
            time.sleep(0.02)
        assert service.store.job("job")["passed_count"] == 1 and [url for url in full if "slow" not in url] == []
    finally:
        service.close()


@pytest.mark.parametrize("config", [{}, {"app_version": "1.1.1"}, {"app_version": "both", "profile": "legacy"}])
def test_app_version_of_a_stored_job_is_ignored(monkeypatch, tmp_path: Path, config: dict) -> None:
    """Jobs written by an older server name an App version or a gate profile; there is only the current App now."""
    monkeypatch.setattr(server.core, "quick_scan_group", lambda url, candidates: (
        url, {"source": dict(candidates[0]), "bookUrls": ["https://example.com/book/1"]}, {"pipelineStage": "quick-scan", "stages": {"search": True}}))
    monkeypatch.setattr(server.core, "validate_group", lambda url, candidates, quick_seed=None: (url, dict(candidates[0]), _full_detail()))
    service = server.ValidationService(server.ServerSettings(db_path=tmp_path / "jobs.sqlite3", max_workers=2, max_jobs=1))
    try:
        groups = server.prepare_source_groups([_source("https://example.com", "A"), _source("https://other.example", "B")])
        service.store.create_job("job", groups, {"rounds": 1, "min_pass_rounds": 1, **config}, "test.json")
        loaded = service._load_config(service.store.job("job"))
        assert not {"app_version", "profile"} & set(loaded)
        assert service.submit("job")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and service.store.job("job")["status"] not in {"completed", "failed", "cancelled"}:
            time.sleep(0.02)
        job = service.store.job("job")
        assert job["status"] == "completed" and job["passed_count"] == 2
        while time.monotonic() < deadline and not any(event["stage"] == "completed" for event in service.store.events("job")):
            time.sleep(0.02)  # written just after the status
        assert any(event["stage"] == "completed" and f"App {server.app_profiles.APP_VERSION}" in event["message"]
                   for event in service.store.events("job"))
    finally:
        service.close()


def test_amd_micro_profile_clamps_runtime_limits(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("READORI_VALIDATOR_EXECUTOR_PROFILE", "amd-micro")
    monkeypatch.setenv("READORI_VALIDATOR_MAX_WORKERS", "16")
    monkeypatch.setenv("READORI_VALIDATOR_MAX_JOBS", "4")
    monkeypatch.setenv("READORI_VALIDATOR_DOMAIN_CONCURRENCY", "8")
    settings = server.ServerSettings.from_env()
    assert settings.amd_micro is True
    assert settings.max_workers == 1
    assert settings.max_jobs == 1
    assert settings.default_domain_concurrency == 1

    settings = server.ServerSettings(db_path=tmp_path / "amd.sqlite3", max_workers=16, max_jobs=4, amd_micro=True)
    service = server.ValidationService(settings)
    try:
        config = service._load_config({"config_json": '{"workers":16,"domain_concurrency":8,"rounds":5,"min_pass_rounds":5}'})
        assert config["workers"] == 1
        assert config["domain_concurrency"] == 1
        assert config["rounds"] == 2
    finally:
        service.close()


def test_result_export_is_not_truncated_at_one_thousand_sources(tmp_path: Path) -> None:
    settings = server.ServerSettings(db_path=tmp_path / "jobs.sqlite3", max_jobs=1)
    store = server.JobStore(settings.db_path)
    service = server.ValidationService(settings, store)
    try:
        groups = server.prepare_source_groups(
            [_source(f"https://example-{index}.com", f"Example {index}") for index in range(1005)]
        )
        store.create_job("large-job", groups, {"rounds": 1, "min_pass_rounds": 1}, "large.json")
        for row in store.all_sources("large-job"):
            store.update_source(
                "large-job",
                row["source_key"],
                quick_status="passed",
                full_status="passed",
                stability_pass_count=1,
                stability_last_round=1,
                final_status="passed",
                result_json=row["source_json"],
            )
        assert len(service.result("large-job")) == 1005
    finally:
        service.close()
