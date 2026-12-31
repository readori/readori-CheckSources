"""R143 WP-B1: the App rules wired into validate_source_packages (offline; no network)."""
from __future__ import annotations

import base64
import json
import threading
from pathlib import Path
from typing import Any

import pytest
import requests

from validator import app_profiles, net_guard
from validator import validate_source_packages as validator

ROOT = Path(__file__).resolve().parents[1]

needs_js = pytest.mark.skipif(
    not validator.node_binary_path() and validator.quickjs is None,
    reason="no JS engine (node / quickjs) available",
)


class _FakeResponse:
    status_code = 200
    text = ""
    content = b""
    url = "https://a.example"
    headers: dict[str, str] = {}


@pytest.fixture
def offline(monkeypatch):
    """No network: every fetch returns an empty body, every session.get returns an empty 200."""
    fetched: list[str] = []

    def fake_fetch_text(_session, url, *_args, **_kwargs):
        fetched.append(url)
        return "", url, 0

    monkeypatch.setattr(validator, "fetch_text", fake_fetch_text)
    monkeypatch.setattr(requests.Session, "get", lambda self, url, **kwargs: _FakeResponse())
    return fetched


def _request_search(src: dict[str, Any], keyword: str = "abc"):
    return validator.request_search_or_explore(requests.Session(), src, validator.make_runtime(src), keyword)


# ---------------------------------------------------------------- A1 search url


@needs_js
def test_search_script_is_evaluated(offline) -> None:
    src = {
        "bookSourceUrl": "https://a.example",
        "searchUrl": "@js:\nvar host = 'https://a.example';\nhost + '/s?q=' + key + '&p=' + page",
        "ruleSearch": {"bookList": ".b"},
    }
    assert _request_search(src)[0] == "https://a.example/s?q=abc&p=1"


@needs_js
def test_search_script_keeps_its_post_body(offline) -> None:
    src = {
        "bookSourceUrl": "https://a.example",
        "searchUrl": "@js:\nresult=\"http://api.example/H.ashx,\"+`{\"body\":\"key=${key}\",\"method\":\"POST\"}`",
        "ruleSearch": {"bookList": ".b"},
    }
    _url, method, options = _request_search(src)
    assert method == "POST"
    assert "key=abc" in (options["body"] or "")


# ---------------------------------------------------------------- A2 decode view in the pipeline


def _explore_only_source() -> dict[str, Any]:
    return {
        "bookSourceName": "R143",
        "bookSourceUrl": "https://a.example",
        "exploreUrl": [{"title": "a", "url": "/c/1"}],
        "ruleExplore": {"bookList": ".b"},
    }


def test_quick_scan_reads_an_array_explore(offline) -> None:
    src = _explore_only_source()
    validator.quick_scan_single_source(src)
    assert "https://a.example/c/1" in offline
    assert isinstance(src["exploreUrl"], list)  # the caller's record is never rewritten


def test_a_source_without_an_address_is_rejected_like_the_app_import(offline) -> None:
    src = {"bookSourceName": "n", "searchUrl": "/s?q={{key}}", "ruleSearch": {"bookList": ".b"}}
    passed, seed, detail = validator.quick_scan_single_source(src)
    assert (passed, seed) == (False, None)
    assert detail["failureReason"] == "app import rejects source" and "bookSourceUrl" in detail["error"]
    outcome, record, full_detail = validator.validate_single_source(src)
    assert outcome.passed is False and record is None
    assert full_detail["failureReason"] == "app import rejects source"


def test_stringified_rule_objects_are_unwrapped(offline) -> None:
    src = {
        "bookSourceUrl": "https://a.example",
        "searchUrl": "/s?q={{key}}",
        "ruleSearch": json.dumps({"bookList": ".b", "name": "a@text"}),
    }
    passed, _seed, detail = validator.quick_scan_single_source(src)
    assert passed is False
    assert detail["failureReason"] != "missing search/explore rule"
    # a plain string is the Legado shorthand for ruleSearch.bookList
    _passed, _seed, detail = validator.quick_scan_single_source(dict(src, ruleSearch=".b li"))
    assert detail["failureReason"] != "missing search/explore rule"


def test_object_header_no_longer_crashes_make_runtime() -> None:
    runtime = validator.make_runtime({"bookSourceUrl": "https://a.example", "header": {"User-Agent": "UA-R143"}})
    assert runtime.headers["User-Agent"] == "UA-R143"
    assert json.loads(runtime.source_header) == {"User-Agent": "UA-R143"}


# ---------------------------------------------------------------- output record / pass tag / group token


def _stub_full_chain(monkeypatch, seen: dict[str, Any]) -> None:
    def fake_candidates(_session, src, _runtime, modes=("search", "explore")):
        seen["explore"] = src.get("exploreUrl", "<missing>")
        return ["https://a.example/book/1"], "https://a.example"

    monkeypatch.setattr(validator, "fetch_book_candidates", fake_candidates)
    monkeypatch.setattr(validator, "recover_book_detail_url_from_reader_candidate", lambda *_a, **_k: "")
    monkeypatch.setattr(validator, "fetch_book_info", lambda *_a, **_k: (True, "Book", "https://a.example/toc", ""))
    monkeypatch.setattr(
        validator,
        "resolve_toc_source",
        lambda *_a, **_k: (True, "https://a.example/toc", "https://a.example/c/1", "Chapter 1", 1, 3, 3),
    )
    monkeypatch.setattr(validator, "resolve_chapter_content", lambda *_a, **_k: (True, "正文" * 40, 1))


def test_output_record_keeps_original_arrays_and_uses_s3_pass_tag(offline, monkeypatch) -> None:
    seen: dict[str, Any] = {}
    _stub_full_chain(monkeypatch, seen)
    src = {
        "bookSourceName": "R143",
        "bookSourceUrl": "https://a.example",
        "searchUrl": "/s?q={{key}}",
        "ruleSearch": {"bookList": ".b"},
        "exploreUrl": [{"title": "a", "url": "/c/1"}],
        "customTag": "old",
        "bookSourceGroup": "old-group",
    }
    mmdd = validator.current_validation_group_tag()
    outcome, record, detail = validator.validate_single_source(src)
    assert outcome.passed and record is not None
    assert seen["explore"] == '[{"title":"a","url":"/c/1"}]'  # rules ran on the App decode view
    assert isinstance(record["exploreUrl"], list)  # output keeps the original value
    assert record["customTag"] == app_profiles.VALIDATED_PASS_TAG == "✅ 完整验证通过（书籍+详情+目录+正文）"
    assert record["bookSourceGroup"] == mmdd


# ---------------------------------------------------------------- worker threads


def test_worker_threads_inherit_the_network_policy(monkeypatch) -> None:
    url = "https://round.example"
    groups = {url: [{"bookSourceName": "R", "bookSourceUrl": url}]}
    seen: list[bool] = []

    def fake_validate(key, _candidates, quick_seed=None):
        seen.append(net_guard.network_allows_private())
        return key, None, {"stages": {}}

    monkeypatch.setattr(validator, "validate_group", fake_validate)
    with validator.network_policy_scope(False):
        validator.run_round_with_idle_timeout([url], groups, 1, 1, 30, 30)
        validator.run_parallel_stage("full-validation", [url], groups, 1, 30, 30, lambda key: fake_validate(key, None))
    assert seen == [False, False]


# ---------------------------------------------------------------- pipeline with fake stages


PLAIN = {
    "bookSourceName": "Plain",
    "bookSourceUrl": "https://plain.example",
    "searchUrl": "/s?q={{key}}",
    "ruleSearch": {"bookList": ".b", "name": "a@text"},
}


def _install_fake_stages(monkeypatch) -> None:
    def fake_quick(url, candidates):
        return url, {"source": dict(candidates[0]), "bookUrls": ["https://x.example/b/1"]}, {
            "bookSourceUrl": url, "pipelineStage": "quick-scan", "stages": {"search": True},
        }

    def fake_full(url, candidates, quick_seed=None):
        record = {**candidates[0], "customTag": app_profiles.VALIDATED_PASS_TAG}
        record["__readoriValidation"] = {"bookTitle": url, "bookAuthor": "A", "sampleBookUrl": url}
        return url, record, {"bookSourceUrl": url, "pipelineStage": "full-validation", "stages": {}}

    monkeypatch.setattr(validator, "quick_scan_group", fake_quick)
    monkeypatch.setattr(validator, "validate_group", fake_full)


# ---------------------------------------------------------------- CLI


def _write_input(tmp_path: Path) -> Path:
    fixture = tmp_path / "sources.json"
    fixture.write_text(json.dumps([PLAIN], ensure_ascii=False), encoding="utf-8")
    return fixture


def test_cli_ignores_an_old_app_version_argument(monkeypatch, tmp_path, capsys) -> None:
    """Scripts written for an older tool keep working: the argument is accepted, explained once and has no effect."""
    fixture = _write_input(tmp_path)
    runs: list[tuple] = []

    def fake_run(*args):
        runs.append(args[2:])
        return {"summary": {}, "results": [], "passedSources": []}, []

    monkeypatch.setattr(validator, "run_staged_pipeline", fake_run)
    common = ["--input", str(fixture), "--report-only", "--no-mirror", "--report-path", str(tmp_path / "r.json")]
    assert validator.main(common) == 0
    captured = capsys.readouterr()
    assert app_profiles.APP_RULES_TEXT in captured.out.splitlines() and "--app-version" not in captured.err
    for value in ("1.1.1", "both", "9.9"):
        assert validator.main(common + ["--app-version", value]) == 0
        captured = capsys.readouterr()
        assert captured.err.count(app_profiles.APP_VERSION_OPTION_NOTICE) == 1
        assert app_profiles.APP_RULES_TEXT in captured.out.splitlines()
    assert len(runs) == 4 and all(run == runs[0] for run in runs)


def test_cli_writes_one_validated_file(monkeypatch, tmp_path) -> None:
    fixture = _write_input(tmp_path)
    monkeypatch.setattr(
        validator,
        "run_staged_pipeline",
        lambda *args: ({"summary": {}, "results": [], "passedSources": []}, []),
    )
    out = tmp_path / "validated.json"
    rc = validator.main([
        "--input", str(fixture), "--no-mirror",
        "--report-path", str(tmp_path / "r.json"),
        "--validated-output", str(out), "--validated-output-full", str(tmp_path / "full.json"),
    ])
    assert rc == 0
    assert sorted(path.name for path in tmp_path.iterdir()) == ["full.json", "r.json", "sources.json", "validated.json"]


def test_staged_pipeline_summary_carries_the_app_version(monkeypatch) -> None:
    groups = validator.group_sources([PLAIN])
    _install_fake_stages(monkeypatch)
    report, passed = validator.run_staged_pipeline(list(groups), groups, 1, 1, 5, 5, 1, 1, 30)
    summary = report["summary"]
    assert summary["appVersion"] == app_profiles.APP_VERSION
    assert not {"appProfile", "profiles", "compatibility"} & set(summary)
    assert summary["appVerdicts"] == {"pass": 1, "readable": 0, "invalid": 0, "needsInteraction": 0, "needsAppCheck": 0, "timeout": 0}
    assert report["results"][0]["appVerdict"] == "pass" and "compatibility" not in report["results"][0]
    assert len(passed) == 1 and "__readoriValidation" not in passed[0]


def test_empty_detail_carries_app_fields() -> None:
    detail = validator._empty_detail({"bookSourceName": "x", "bookSourceUrl": "https://a.example"})
    assert detail["appVerdict"] == ""
    assert detail["suppressedInteractions"] == []
    assert detail["failureBeforeInteraction"] is False


# ---------------------------------------------------------------- R139 carry-over: score_candidate


def test_score_candidate_tolerates_bad_types() -> None:
    bad = {"bookSourceUrl": "https://a.example", "customTag": ["x"], "weight": "abc", "searchUrl": "/s"}
    assert validator.score_candidate(bad) == 100  # searchUrl counts for completeness only
    assert validator.score_candidate({"customTag": 5, "weight": None}) == 0
    assert validator.score_candidate({"weight": "7"}) == 7
    assert validator.score_candidate({"weight": 3.9}) == 3
    assert validator.score_candidate({"weight": float("nan")}) == 0
    assert validator.score_candidate({"customTag": app_profiles.VALIDATED_PASS_TAG}) == 40_000
    groups = validator.group_sources([
        bad,
        dict(bad, customTag={"a": 1}, weight=[1]),
        dict(bad, bookSourceUrl="https://b.example", customTag=None, weight={"x": 1}),
    ])
    assert len(groups) == 2


def test_validator_does_not_write_the_legacy_pass_tag() -> None:
    text = (ROOT / "validator" / "validate_source_packages.py").read_text(encoding="utf-8")
    assert "✅ 书籍+详情+目录+正文通过" not in text
    assert "app_profiles.bind_context(worker)" in text
    assert text.count("app_profiles.app_decode_view(original)") == 2


# ======================================================================================================
# WP-B2: JS runtime (CryptoJS, App globals) and the S1 interaction model
# ======================================================================================================

needs_node = pytest.mark.skipif(not validator.node_binary_path(), reason="node is not available")
needs_quickjs = pytest.mark.skipif(validator.quickjs is None, reason="quickjs is not installed")

AES_MESSAGE_JS = (
    "CryptoJS.AES.encrypt('Message', CryptoJS.enc.Utf8.parse('0123456789abcdef'),"
    " {iv: CryptoJS.enc.Utf8.parse('abcdef0123456789')}).toString()"
)
AES_MESSAGE_B64 = "xjStDeDPpBHzGy+poB0qYA=="
ROLLUP_JSLIB = "var CryptoJS=CryptoJS||function(){return {mine:true}}();"


def _plain_runtime(js_lib: str | None = None) -> validator.RuleRuntime:
    """A directly constructed runtime: interaction is allowed (legacy behavior), like the existing unit tests."""
    return validator.RuleRuntime(
        source_url="https://a.example",
        base_url="https://a.example",
        book_source_url="https://a.example",
        headers={},
        js_lib=js_lib,
    )


def _run_js(
    code: str,
    runtime: validator.RuleRuntime | None = None,
    js_lib: str | None = None,
) -> tuple[str, str | None]:
    """evaluate_js, then surface the stage's script error the way the pipeline does."""
    rt = runtime or _plain_runtime(js_lib)
    sink = validator.begin_script_error_stage(rt)
    out = validator.evaluate_js(code, "", rt)
    try:
        validator.finish_script_error_stage(rt, sink, {}, "search")
    except validator.RuleScriptError as exc:
        return out, str(exc)
    return out, None


# ---------------------------------------------------------------- A3 CryptoJS


@needs_js
def test_cryptojs_aes_encrypt(offline) -> None:
    out, error = _run_js(AES_MESSAGE_JS)
    assert (out, error) == (AES_MESSAGE_B64, None)


@needs_js
def test_cryptojs_jslib_rollup_shadowing(offline) -> None:
    # evaluate_js maps the string "undefined" to "", so prefix the value.
    code = "'mine=' + String(CryptoJS.mine)"
    assert _run_js(code, js_lib=ROLLUP_JSLIB) == ("mine=true", None)  # self-defined: builtin is not installed


@needs_js
def test_cryptojs_is_installed_only_when_the_text_names_it(offline) -> None:
    global_type = "typeof globalThis['Crypto'+'JS']"
    assert _run_js("'t=' + typeof CryptoJS.MD5('Message')") == ("t=object", None)
    out, error = _run_js("CryptoJS.AES.CBC.encrypt('abc','k')")
    assert out == "" and error is not None and error.startswith("TypeError")
    assert _run_js(f"'g=' + {global_type}") == ("g=undefined", None)  # an obfuscated global lookup stays undefined
    assert _run_js("'g=' + typeof CryptoJS") == ("g=object", None)


@needs_js
def test_cryptojs_passphrase_and_des(offline) -> None:
    decrypt = "CryptoJS.AES.decrypt('U2FsdGVkX18BAgMEBQYHCMemLnc0RQ221UfFXRPKuHg=','secret').toString(CryptoJS.enc.Utf8)"
    assert _run_js(decrypt) == ("Message", None)
    des = (
        "CryptoJS.DES.encrypt('Message', CryptoJS.enc.Utf8.parse('12345678'),"
        " {iv: CryptoJS.enc.Utf8.parse('12345678')}).toString()"
    )
    assert _run_js(des) == ("dg70b6zDmjU=", None)
    md5 = "CryptoJS.MD5('Message').toString()"
    assert _run_js(md5) == ("4c2a8fe7eaf24721cc7a9f0175115bd4", None)


@needs_js
def test_app_globals_in_js(offline) -> None:
    code = "btoa('你') + '|' + atob('5L2g').length + '|' + btoa(atob('5P8=')) + '|' + md5('Message') + '|' + atob('###')"
    assert _run_js(code) == ("5L2g|3|5P8=|4c2a8fe7eaf24721cc7a9f0175115bd4|###", None)


@needs_js
def test_java_base64_is_binary_safe_without_global_atob(offline) -> None:
    # latin1 round trip through the prelude's Base64 (no Buffer on the QuickJS path): bytes e4 ff -> "5P8="
    code = "Base64.getEncoder().encodeToString([-28, -1]).trim() + '|' + Base64.decode('5P8=', 0).join(',')"
    assert _run_js(code) == ("5P8=|-28,-1", None)
    code = "__readoriLatin1Btoa('\\u00e4\\u00ff') + '|' + __readoriLatin1Atob('5P8=').length + '|' + __readoriLatin1Btoa('')"
    assert _run_js(code) == ("5P8=|2|", None)


# ---------------------------------------------------------------- native bridge parity (node vs Python)


@needs_node
def test_node_native_bridges_match_python_natives(offline) -> None:
    key = "30313233343536373839616263646566"
    iv = "61626364656630313233343536373839"
    block = "4d657373616765" + "09" * 9
    cases = [
        ("__readoriCryptoJSCipher", ["e", "AES", "CBC", key, iv, block]),
        ("__readoriCryptoJSCipher", ["d", "AES", "CBC", key, iv, base64.b64decode(AES_MESSAGE_B64).hex()]),
        ("__readoriCryptoJSCipher", ["e", "AES", "ECB", key, "", block]),
        ("__readoriCryptoJSCipher", ["e", "aes", "CFB", key, iv, "4d657373616765"]),
        ("__readoriCryptoJSCipher", ["e", "AES", "OFB", key, iv, "4d657373616765"]),
        ("__readoriCryptoJSCipher", ["e", "AES", "CTR", key, iv, "4d657373616765"]),
        ("__readoriCryptoJSCipher", ["e", "AES", "CBC", key, "6162", block]),  # short iv is zero padded
        ("__readoriCryptoJSCipher", ["e", "DES", "CBC", "3132333435363738", "3132333435363738", "4d657373616765" + "09"]),
        ("__readoriCryptoJSCipher", ["e", "DES", "ECB", "3132333435363738", "", "4d657373616765" + "09"]),
        ("__readoriCryptoJSCipher", ["e", "3DES", "CBC", key + "3031323334353637", "3132333435363738", "4d657373616765" + "09"]),
        ("__readoriCryptoJSCipher", ["e", "DES", "CTR", "3132333435363738", "3132333435363738", "4d657373616765" + "09"]),
        ("__readoriCryptoJSCipher", ["e", "AES", "CBC", "3031323334", iv, block]),  # bad key length
        ("__readoriCryptoJSCipher", ["e", "AES", "CBC", key, iv, "4d65737361"]),  # not block aligned
        ("__readoriCryptoJSCipher", ["e", "AES", "GCM", key, iv, block]),
        ("__readoriCryptoJSCipher", ["e", "RC4", "CBC", key, iv, block]),
        ("__readoriCryptoJSCipher", ["e", "AES", "CBC", "zz", iv, block]),
        ("__readoriCryptoJSDigest", ["MD5", "4d657373616765"]),
        ("__readoriCryptoJSDigest", ["sha-256", "4d657373616765"]),
        ("__readoriCryptoJSDigest", ["SHA512", ""]),
        ("__readoriCryptoJSDigest", ["CRC32", "00"]),
        ("__readoriCryptoJSHmac", ["SHA256", "6b6579", "4d657373616765"]),
        ("__readoriCryptoJSHmac", ["MD5", "6b6579", "4d657373616765"]),
        ("__readoriCryptoJSPBKDF2", ["SHA256", "70617373", "73616c74", 3, 16]),
        ("__readoriCryptoJSPBKDF2", ["MD5", "70617373", "73616c74", 3, 16]),
        ("__readoriCryptoJSPBKDF2", ["SHA1", "70617373", "73616c74", 3, 0]),
    ]
    bridges = {
        "__readoriCryptoJSCipher": app_profiles.cryptojs_cipher_hex,
        "__readoriCryptoJSDigest": app_profiles.cryptojs_digest_hex,
        "__readoriCryptoJSHmac": app_profiles.cryptojs_hmac_hex,
        "__readoriCryptoJSPBKDF2": app_profiles.cryptojs_pbkdf2_hex,
    }
    script = "JSON.stringify(%s.map(function(c) { return this[c[0]].apply(null, c[1]); }, this))" % json.dumps(cases)
    rt = _plain_runtime()
    node_values = json.loads(validator.evaluate_js_with_node(script, "", rt))
    expected = [bridges[name](*args) for name, args in cases]
    assert node_values == expected
    assert expected[0] == base64.b64decode(AES_MESSAGE_B64).hex() and expected[1] == block
    assert expected[11] == "!Invalid key length" and expected[12] == "!data not block aligned"
    random_values = json.loads(
        validator.evaluate_js_with_node(
            "JSON.stringify([__readoriCryptoJSRandom(4).length, __readoriCryptoJSRandom(0), __readoriCryptoJSRandom(2000)])",
            "",
            rt,
        )
    )
    assert random_values == [8, "", "!invalid length"]


@needs_quickjs
def test_quickjs_native_bridges_match_python_natives() -> None:
    """The QuickJS natives are pure JS (python-quickjs cannot call Python under a time limit): same bytes as Python."""
    ctx = validator.make_quickjs_context()
    ctx.eval(app_profiles.QUICKJS_APP_NATIVES_JS)
    key16, key24, key32 = "30313233343536373839616263646566", "31" * 24, "32" * 32
    iv = "61626364656630313233343536373839"
    msg = "4d657373616765" + "09" * 9
    long_msg = bytes(range(200)).hex()
    cases: list[tuple[str, Any, list[Any]]] = []
    for algorithm in ("MD5", "SHA1", "SHA224", "SHA-256", "SHA384", "sha512", "CRC32"):
        for data in ("", "4d657373616765", long_msg):
            cases.append(("__readoriCryptoJSDigest", app_profiles.cryptojs_digest_hex, [algorithm, data]))
            cases.append(("__readoriCryptoJSHmac", app_profiles.cryptojs_hmac_hex, [algorithm, "6b6579", data]))
    cases.append(("__readoriCryptoJSHmac", app_profiles.cryptojs_hmac_hex, ["SHA512", "ab" * 150, long_msg]))
    for hasher in ("SHA1", "SHA256", "SHA384", "SHA512", "MD5"):
        cases.append(("__readoriCryptoJSPBKDF2", app_profiles.cryptojs_pbkdf2_hex, [hasher, "70617373", "73616c74", 3, 70]))
    for mode in ("CBC", "ECB", "CFB", "OFB", "CTR", "GCM"):
        for key in (key16, key24, key32):
            for operation in ("e", "d"):
                cases.append(("__readoriCryptoJSCipher", app_profiles.cryptojs_cipher_hex, [operation, "AES", mode, key, iv, long_msg[:96]]))
        for algorithm, key in (("DES", "3132333435363738"), ("3DES", key24)):
            cases.append(("__readoriCryptoJSCipher", app_profiles.cryptojs_cipher_hex, ["e", algorithm, mode, key, iv[:16], msg + "09"]))
            cases.append(("__readoriCryptoJSCipher", app_profiles.cryptojs_cipher_hex, ["d", algorithm, mode, key, "", long_msg[:64]]))
    cases += [
        ("__readoriCryptoJSCipher", app_profiles.cryptojs_cipher_hex, ["e", "AES", "CTR", key16, "ff" * 16, long_msg[:100]]),
        ("__readoriCryptoJSCipher", app_profiles.cryptojs_cipher_hex, ["e", "AES", "CBC", key16, "6162", msg]),
        ("__readoriCryptoJSCipher", app_profiles.cryptojs_cipher_hex, ["e", "AES", "CBC", "3031323334", iv, msg]),
        ("__readoriCryptoJSCipher", app_profiles.cryptojs_cipher_hex, ["e", "AES", "CBC", key16, iv, "4d65737361"]),
        ("__readoriCryptoJSCipher", app_profiles.cryptojs_cipher_hex, ["e", "RC4", "CBC", key16, iv, msg]),
        ("__readoriCryptoJSCipher", app_profiles.cryptojs_cipher_hex, ["e", "AES", "CBC", "zz", iv, msg]),
        ("__readoriCryptoJSPBKDF2", app_profiles.cryptojs_pbkdf2_hex, ["SHA256", "zz", "00", 1, 4]),
        ("__readoriCryptoJSPBKDF2", app_profiles.cryptojs_pbkdf2_hex, ["SHA256", "00", "00", 1, 0]),
    ]
    mismatches = []
    for name, python_native, args in cases:
        got = ctx.eval("%s.apply(null, %s)" % (name, json.dumps(args)))
        expected = python_native(*args)
        if got != expected:
            mismatches.append((name, args, expected, got))
    assert mismatches == []
    assert ctx.eval("__readoriCryptoJSRandom(4).length") == 8
    assert ctx.eval("[__readoriCryptoJSRandom(0), __readoriCryptoJSRandom(2000)].join('|')") == "|!invalid length"
    for text in ("", "Message", "你好", "aäÿ", "😀x"):
        assert ctx.eval("btoa(%s)" % json.dumps(text)) == app_profiles.app_btoa(text)
        assert ctx.eval("md5(%s)" % json.dumps(text)) == app_profiles.app_md5(text)
        assert ctx.eval("sha256(%s)" % json.dumps(text)) == app_profiles.app_sha256(text)
    for text in ("", "5L2g", "###", "TWVzc2FnZQ==", "TWVzc2FnZQ", "/w==", "7aCA", "8J+YgA==", "TW Vz", "w4w=", "9J+Ygg=="):
        assert ctx.eval("atob(%s)" % json.dumps(text)) == app_profiles.app_atob(text)


@needs_quickjs
def test_quickjs_python_natives_run_through_replay(monkeypatch) -> None:
    """A time-limited QuickJS cannot call Python: natives are answered from a cache after a replay, each executed once."""
    fetched: list[str] = []

    def fake_fetch(_session, url, *_args, **_kwargs):
        fetched.append(url)
        return f"<div class='x'>page-{url[-1]}</div>", url, 200

    monkeypatch.setattr(validator, "fetch_text", fake_fetch)
    monkeypatch.setattr(validator, "node_binary_path", lambda: "")
    rt = _plain_runtime()
    code = (
        "java.put('k', 'v'); var a = java.ajax('/p1'); var b = java.ajax('/p2');"
        " java.getString('class.x@text', a) + '|' + java.getString('class.x@text', b) + '|' + java.ajax('/p1').length"
    )
    assert validator.evaluate_js(code, "", rt) == "page-1|page-2|" + str(len("<div class='x'>page-1</div>"))
    assert fetched == ["https://a.example/p1", "https://a.example/p2", "https://a.example/p1"]
    assert (rt.variables or {}).get("k") == "v"
    assert validator.evaluate_js("java.getString('class.x@text', '<b class=x>t</b>')", "", rt) == "t"


@needs_quickjs
def test_quickjs_replay_defers_interactions_and_script_errors_to_the_final_attempt(monkeypatch) -> None:
    monkeypatch.setattr(validator, "node_binary_path", lambda: "")
    src = {"bookSourceName": "R143", "bookSourceUrl": "https://a.example", "searchUrl": "/s?q={{key}}", "ruleSearch": {"bookList": ".b"}}
    rt = validator.make_runtime(src)
    code = "var t = java.getString('class.x@text', '<b class=x>t</b>'); java.startBrowserAwait('https://a.example/v', 'v'); t"
    out, error = _run_js(code, runtime=rt)
    assert out == ""
    assert error is not None and "验证结果为空" in error and "__readoriNativeMiss" not in error
    assert rt.interaction_state["kinds"] == ["startBrowserAwait"]


def test_quickjs_value_text_matches_the_node_runner() -> None:
    class FakeObject:
        def json(self) -> str:
            return '{"n":""}'

    class FakeFunction:
        def json(self) -> None:
            return None

    assert validator.quickjs_value_text(None) == ""
    assert validator.quickjs_value_text("s") == "s"
    assert validator.quickjs_value_text(True) == "true"
    assert validator.quickjs_value_text(False) == "false"
    assert validator.quickjs_value_text(5) == "5"
    assert validator.quickjs_value_text(1.0) == "1"
    assert validator.quickjs_value_text(1.5) == "1.5"
    assert validator.quickjs_value_text(float("nan")) == "NaN"
    assert validator.quickjs_value_text(float("-inf")) == "-Infinity"
    assert validator.quickjs_value_text(FakeObject()) == '{"n":""}'
    assert validator.quickjs_value_text(FakeFunction()) == ""


@needs_quickjs
def test_quickjs_object_results_are_json_like_node() -> None:
    assert validator.evaluate_js('({n:""});', "", _plain_runtime()) == '{"n":""}'
    assert validator.evaluate_js("[1, 'a', {x: 1}]", "", _plain_runtime()) == '[1,"a",{"x":1}]'
    assert validator.evaluate_js("1 < 2", "", _plain_runtime()) == "true"


def test_jsonpath_accepts_a_bare_property_right_after_a_bracket_like_jayway() -> None:
    data = {"data": {"page": [{"image": "a"}, {"image": "b"}]}}
    expr = validator.parse_jsonpath_expression("$.data.page[*]image")
    assert [m.value for m in expr.find(data)] == ["a", "b"]
    quoted = validator.parse_jsonpath_expression("$.data['pa]ge'][0]image")
    assert [m.value for m in quoted.find({"data": {"pa]ge": [{"image": "z"}]}})] == ["z"]


# ---------------------------------------------------------------- QuickJS install order (recorded, no quickjs needed)


class _RecordingContext:
    """Stands in for quickjs.Context: records add_callable / set / eval so the install order can be asserted."""

    def __init__(self) -> None:
        self.ops: list[tuple[str, str]] = []

    def set_time_limit(self, *_args) -> None:
        pass

    def set_memory_limit(self, *_args) -> None:
        pass

    def set(self, name, _value) -> None:
        self.ops.append(("set", name))

    def add_callable(self, name, _function) -> None:
        self.ops.append(("callable", name))

    def eval(self, source):
        self.ops.append(("eval", source))
        return None


def _quickjs_op_names(ops: list[tuple[str, str]]) -> list[str]:
    names: list[str] = []
    prelude = validator._build_java_api_js(_plain_runtime())
    for kind, value in ops:
        if kind != "eval":
            names.append(f"{kind}:{value}")
        elif value == prelude:
            names.append("eval:prelude")
        elif value == app_profiles.QUICKJS_APP_NATIVES_JS:
            names.append("eval:app-natives")
        elif value == app_profiles.APP_CRYPTOJS_BUILTIN:
            names.append("eval:builtin-cryptojs")
        elif value == ROLLUP_JSLIB:
            names.append("eval:jslib")
        elif "CryptoJS.mine" in value:
            names.append("eval:code")
    return names


def _is_app_native(op_name: str) -> bool:
    name = op_name.split(":", 1)[1]
    return name in ("btoa", "atob", "md5", "sha256") or name.startswith(("__readoriCryptoJS", "__readoriRecordSuppressed"))


def _recorded_quickjs_run(monkeypatch, code: str, js_lib: str | None) -> list[str]:
    ctx = _RecordingContext()
    monkeypatch.setattr(validator, "make_quickjs_context", lambda: ctx)
    monkeypatch.setattr(validator, "node_binary_path", lambda: "")
    rt = _plain_runtime(js_lib)
    validator.evaluate_js(code, "", rt)
    return _quickjs_op_names(ctx.ops)


def test_quickjs_path_installs_app_globals_and_cryptojs_in_order(monkeypatch) -> None:
    code = "String(CryptoJS.mine)"
    ops = _recorded_quickjs_run(monkeypatch, code, ROLLUP_JSLIB)
    # python-quickjs cannot call back into Python while a time limit is set: the App globals / CryptoJS bridges /
    # interaction log are one pure-JS install (no add_callable) that comes before the java prelude.
    assert not [name for name in ops if name.startswith("callable:") and _is_app_native(name)]
    assert "set:__readoriAllowsUserInteraction" in ops
    order = [name for name in ops if name.startswith("eval:")]
    # jsLib defines CryptoJS itself: no builtin before it; the code references CryptoJS without defining it, so the
    # builtin is installed (and is a no-op at runtime because the global already exists).
    assert order[:5] == ["eval:app-natives", "eval:prelude", "eval:jslib", "eval:builtin-cryptojs", "eval:code"]

    ops = _recorded_quickjs_run(monkeypatch, code, "var helper = 1; CryptoJS.AES;")
    order = [name for name in ops if name.startswith("eval:")]
    assert order.index("eval:builtin-cryptojs") < order.index("eval:code")

    ops = _recorded_quickjs_run(monkeypatch, "1 + 1", None)
    assert "eval:builtin-cryptojs" not in ops  # not referenced: not installed


# ---------------------------------------------------------------- S1: interaction is blocked in the pipeline runtime


@needs_js
def test_suppressed_start_browser_await_is_script_error(offline) -> None:
    src = {"bookSourceName": "R143", "bookSourceUrl": "https://a.example", "searchUrl": "/s?q={{key}}", "ruleSearch": {"bookList": ".b"}}
    rt = validator.make_runtime(src)
    assert rt.allows_user_interaction is False
    out, error = _run_js("java.startBrowserAwait('https://a.example/v', 'v').body()", runtime=rt)
    assert out == ""
    assert error is not None and "验证结果为空" in error
    assert rt.interaction_state["kinds"] == ["startBrowserAwait"]
    assert rt.interaction_state["failuresAtFirst"] == 0
    assert offline == []  # nothing was prefetched or requested for the blocked browser URL


@needs_js
def test_suppressed_interaction_state_is_shared_with_child_runtimes(offline) -> None:
    src = {"bookSourceUrl": "https://a.example"}
    rt = validator.make_runtime(src)
    child = validator.RuleRuntime(**{**rt.__dict__, "base_url": "https://a.example/x"})
    _run_js("java.getVerificationCode('https://a.example/c.png')", runtime=child)
    assert rt.interaction_state["kinds"] == ["getVerificationCode"]


@needs_js
def test_other_interaction_apis_are_recorded_like_the_app(offline) -> None:
    rt = validator.make_runtime({"bookSourceUrl": "https://a.example"})
    code = (
        "var a = java.showReadingBrowser('https://a.example/r', 't').body();"
        "var b = java.showBrowser('https://a.example/u', '<p>x</p>', '').body();"
        "var c = java.showBrowser('https://a.example/u', '', '').body();"
        "var d = java.startBrowserDp('weixin://dl', 't');"
        "var e = java.startBrowserDp('https://a.example/d', 't');"
        "var f = java.getVerificationCode('https://a.example/c.png');"
        "var g = java.startBrowser('https://a.example/l', 't');"
        "java.openUrl('https://a.example/o');"
        "'done:' + a + b + c + d + e + f + g"
    )
    out, error = _run_js(code, runtime=rt)
    assert (out, error) == ("done:", None)  # showReadingBrowser / showBrowser answer with empty bodies, no throw
    # openUrl and non-http deep links are not recorded (BookSourceBrowserBridge only records the browser calls)
    assert rt.interaction_state["kinds"] == ["startBrowserAwait", "showBrowser", "startBrowser", "getVerificationCode"]
    only_dp = validator.make_runtime({"bookSourceUrl": "https://a.example"})
    _run_js("java.startBrowserDp('weixin://dl', 't'); java.openUrl('https://a.example/o'); 'x'", runtime=only_dp)
    assert only_dp.interaction_state["kinds"] == []
    assert only_dp.interaction_state["failuresAtFirst"] is None


@needs_js
def test_directly_constructed_runtime_keeps_browser_await_get_behavior(offline, monkeypatch) -> None:
    monkeypatch.setattr(
        validator,
        "fetch_text",
        lambda _session, url, *_args, **_kwargs: (("<p>verified</p>" if url.endswith("/v") else ""), url, 200),
    )
    rt = _plain_runtime()
    assert rt.allows_user_interaction is True and rt.interaction_state is None
    out, error = _run_js("java.startBrowserAwait('https://a.example/v', 'v').body()", runtime=rt)
    assert (out, error) == ("<p>verified</p>", None)
    assert rt.interaction_state is None


def test_note_failure_and_first_record_semantics() -> None:
    rt = validator.make_runtime({"bookSourceUrl": "https://a.example"})
    validator.note_app_validation_failure(rt)
    validator.record_suppressed_interaction(rt, "startBrowserAwait")
    validator.record_suppressed_interaction(rt, "startBrowserAwait")
    validator.record_suppressed_interaction(rt, "showBrowser")
    validator.note_app_validation_failure(rt)
    assert rt.interaction_state == {"kinds": ["startBrowserAwait", "showBrowser"], "failuresAtFirst": 1, "failures": 2, "appOnly": []}
    detail: dict[str, Any] = {}
    validator.apply_interaction_state_to_detail(detail, rt.interaction_state)
    assert detail == {"suppressedInteractions": ["startBrowserAwait", "showBrowser"], "failureBeforeInteraction": True}
    # a plain runtime has no state: recording is a no-op
    plain = _plain_runtime()
    validator.record_suppressed_interaction(plain, "startBrowser")
    validator.note_app_validation_failure(plain)
    assert plain.interaction_state is None


# ---------------------------------------------------------------- S1: pipeline verdicts

BOOK_PAGE = "<html><body><div class='b'><a href='/b/1'>Book One</a></div></body></html>"


def _run_pipeline(src: dict[str, Any]) -> dict[str, Any]:
    groups = validator.group_sources([src])
    report, _passed = validator.run_staged_pipeline(list(groups), groups, 1, 1, 30, 30, 1, 1, 60)
    results = report["results"]
    assert len(results) == 1
    return results[0]


@pytest.fixture
def book_pages(monkeypatch):
    """/s?... returns nothing (status 0); every other page is a one-book list. Records the fetched URLs."""
    fetched: list[str] = []

    def fake_fetch_text(_session, url, *_args, **_kwargs):
        fetched.append(url)
        if "/s?" in url:
            return "", url, 0
        return BOOK_PAGE, url, 200

    monkeypatch.setattr(validator, "fetch_text", fake_fetch_text)
    monkeypatch.setattr(requests.Session, "get", lambda self, url, **kwargs: _FakeResponse())
    return fetched


@needs_js
def test_needs_interaction_verdict(book_pages) -> None:
    src = {
        "bookSourceName": "Interactive",
        "bookSourceUrl": "https://a.example",
        "searchUrl": "/p?q={{key}}",
        "ruleSearch": {
            "bookList": "<js>java.startBrowserAwait(baseUrl,'v');result</js>",
            "name": "a@text",
            "bookUrl": "a@href",
        },
    }
    detail = _run_pipeline(src)
    assert detail["appVerdict"] == "needsInteraction"
    assert detail["suppressedInteractions"] == ["startBrowserAwait"]
    assert detail["failureBeforeInteraction"] is False


@needs_js
def test_search_failure_before_interaction_stays_invalid(book_pages) -> None:
    src = {
        "bookSourceName": "SearchFirst",
        "bookSourceUrl": "https://a.example",
        "searchUrl": "/s?q={{key}}",
        "ruleSearch": {"bookList": ".b", "name": "a@text", "bookUrl": "a@href"},
        # R149: a segment without `::` is a title-only header in the App (BookSource.parseExploreUrlField), so the
        # category needs a title for the discovery request (and its interaction) to exist at all.
        "exploreUrl": "分类::/c/1",
        "ruleExplore": {
            "bookList": "<js>java.startBrowserAwait(baseUrl,'v');result</js>",
            "name": "a@text",
            "bookUrl": "a@href",
        },
    }
    detail = _run_pipeline(src)
    assert detail["suppressedInteractions"] == ["startBrowserAwait"]
    assert detail["failureBeforeInteraction"] is True  # search already failed for real
    assert detail["appVerdict"] == "invalid"


@needs_js
def test_interaction_state_travels_from_quick_scan_to_full_validation(book_pages) -> None:
    # Search works and the book page is fine; the detail rule asks for a browser: the quick-scan seed carries the
    # (empty) state, full validation records the interaction and the verdict follows from it.
    src = {
        "bookSourceName": "DetailBrowser",
        "bookSourceUrl": "https://a.example",
        "searchUrl": "/p?q={{key}}",
        "ruleSearch": {"bookList": ".b", "name": "a@text", "bookUrl": "a@href"},
        "ruleBookInfo": {"name": "<js>java.startBrowserAwait(baseUrl,'v');result</js>"},
    }
    passed, seed, detail = validator.quick_scan_single_source(src)
    assert passed and seed is not None
    assert seed["interactionState"] == {"kinds": [], "failuresAtFirst": None, "failures": 0, "appOnly": []}
    assert detail["suppressedInteractions"] == []
    outcome, merged, full_detail = validator.validate_single_source(src, seed)
    assert merged is None and outcome.passed is False
    assert full_detail["suppressedInteractions"] == ["startBrowserAwait"]
    assert full_detail["failureBeforeInteraction"] is False
    assert app_profiles.app_verdict(full_detail, False) == "needsInteraction"
