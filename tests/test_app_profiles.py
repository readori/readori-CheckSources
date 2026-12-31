import base64
import contextvars
import hashlib
import hmac
import re
import threading
from pathlib import Path


from validator import app_profiles as ap

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parents[1]

BUILTIN_SHA256 = "2e812c99be8f324c9f7030e2aa3ff80c324ac39a5ba61025ac9f5e89e9799b28"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _hex(text: str) -> str:
    return text.encode("utf-8").hex()


def test_the_app_version_is_one_constant_used_by_every_text() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+", ap.APP_VERSION)
    assert ap.APP_RULES_TEXT == f"按最新版 App（{ap.APP_VERSION}）判定"
    assert "--app-version" in ap.APP_VERSION_OPTION_NOTICE and ap.APP_RULES_TEXT in ap.APP_VERSION_OPTION_NOTICE
    for name in ("validator", "server", "ui", "cloudflare/public", "cloudflare/src"):  # nothing else spells the number out
        for path in (ROOT / name).rglob("*"):
            if path.suffix in (".py", ".js", ".html") and path.name != "app_profiles.py":
                assert f'"{ap.APP_VERSION}"' not in path.read_text(encoding="utf-8"), path.name


def test_bind_context_carries_a_context_variable_into_a_thread() -> None:
    variable: contextvars.ContextVar[str] = contextvars.ContextVar("r143", default="outside")
    seen: dict[str, str] = {}

    def read(name: str) -> None:
        seen[name] = variable.get()

    token = variable.set("inside")
    try:
        bound = threading.Thread(target=ap.bind_context(read), args=("bound",))
    finally:
        variable.reset(token)
    bare = threading.Thread(target=read, args=("bare",))
    for thread in (bound, bare):
        thread.start()
        thread.join()
    assert seen == {"bound": "inside", "bare": "outside"}


def test_decode_view_explore_and_login_arrays() -> None:
    src = {
        "bookSourceUrl": "https://a.example",
        "exploreUrl": [{"title": "玄幻", "url": "/c/1"}, {"title": "分组"}],
        "loginUi": [{"name": "账号", "type": "text"}],
    }
    snapshot = repr(src)
    view, err = ap.app_decode_view(src)
    assert not err
    assert view["exploreUrl"] == '[{"title":"玄幻","url":"/c/1"},{"title":"分组"}]'
    assert view["loginUi"] == '[{"name":"账号","type":"text"}]'
    assert repr(src) == snapshot and isinstance(src["exploreUrl"], list)
    # sorted keys, unescaped slash
    assert ap.gson_json_text({"b": 1, "a": "x/y"}) == '{"a":"x/y","b":1}'
    assert ap.gson_json_text("scalar") is None


def test_decode_view_rule_subfield_and_scalars() -> None:
    src = {
        "bookSourceUrl": "https://a.example",
        "ruleContent": {"content": {"a": 1}},
        "bookSourceGroup": 12,
        "bookSourceComment": 2.0,
        "variableComment": 1.5,
        "customTag": True,
        "header": {"User-Agent": "UA"},
        "jsLib": None,
    }
    view, _ = ap.app_decode_view(src)
    assert view["ruleContent"]["content"] == '{"a":1}'
    assert view["bookSourceGroup"] == "12"
    assert view["bookSourceComment"] == "2"
    assert view["variableComment"] == "1.5"
    assert view["customTag"] == "true"
    assert view["header"] == {"User-Agent": "UA"}
    assert "jsLib" not in view
    array_header = {"bookSourceUrl": "https://a.example", "header": ["x"]}
    assert ap.app_decode_view(array_header)[0]["header"] == '["x"]'
    assert src["ruleContent"]["content"] == {"a": 1}


def test_decode_view_depth_cap() -> None:
    nested: list = []
    for _ in range(70):
        nested = [nested]
    src = {"bookSourceUrl": "https://a.example", "exploreUrl": nested}
    view, err = ap.app_decode_view(src)
    assert not err and "exploreUrl" not in view
    shallow: list = []
    for _ in range(9):
        shallow = [shallow]
    view, _ = ap.app_decode_view({"bookSourceUrl": "https://a.example", "exploreUrl": shallow})
    assert view["exploreUrl"] == "[" * 10 + "]" * 10


def test_decode_view_serialized_rule_object_and_shorthand() -> None:
    src = {
        "bookSourceUrl": "https://a.example",
        "ruleSearch": '{"bookList":".b","name":"a@text"}',
        "ruleToc": ".list li",
        "ruleBookInfo": "var x=1",
        "ruleContent": '"{\\"content\\":\\"#c\\"}"',
        "ruleExplore": "",
    }
    view, err = ap.app_decode_view(src)
    assert not err
    assert view["ruleSearch"] == {"bookList": ".b", "name": "a@text"}
    assert view["ruleToc"] == {"chapterList": ".list li"}
    assert view["ruleBookInfo"] == {"init": "var x=1"}
    assert view["ruleContent"] == {"content": "#c"}
    assert "ruleExplore" not in view
    # image decrypt alias
    view, _ = ap.app_decode_view({"bookSourceUrl": "u", "ruleContent": {"imageDecrypt": "js"}})
    assert view["ruleContent"]["imageDecode"] == "js"


def test_decode_view_object_and_missing_book_source_url() -> None:
    view, err = ap.app_decode_view({"bookSourceUrl": {"x": 1}})
    assert not err and view["bookSourceUrl"] == '{"x":1}'
    assert ap.app_decode_view({"bookSourceName": "n"})[1].startswith("app import rejects source")


def test_cryptojs_self_define_detection() -> None:
    assert ap.cryptojs_self_defines("var CryptoJS=CryptoJS||function(){}()")
    assert ap.cryptojs_self_defines('root["CryptoJS"] = f')
    assert ap.cryptojs_self_defines("function CryptoJS(){}")
    assert not ap.cryptojs_self_defines("if (CryptoJS == null)")
    assert not ap.cryptojs_self_defines("x => CryptoJS")
    assert not ap.cryptojs_self_defines("no library here")
    assert ap.cryptojs_references("CryptoJS.MD5(x)") and not ap.cryptojs_references("md5(x)")


def test_js_setup_plan() -> None:
    def plan(js_lib: str, code: str) -> tuple[bool, bool]:
        result = ap.app_js_setup_plan(js_lib, code)
        return result["cryptoJSBeforeJsLib"], result["cryptoJSBeforeCode"]

    assert plan("var a = CryptoJS.MD5('x')", "1+1") == (True, False)
    assert plan("var CryptoJS=CryptoJS||function(){}()", "CryptoJS.MD5('x')") == (False, True)
    assert plan("", "") == (False, False)
    assert plan("var CryptoJS=CryptoJS||function(){}()", "var CryptoJS = {}; CryptoJS.x") == (False, False)


def test_builtin_text_is_pinned() -> None:
    assert _sha(ap.APP_CRYPTOJS_BUILTIN) == BUILTIN_SHA256 == ap.APP_CRYPTOJS_BUILTIN_SHA256
    assert len(ap.APP_CRYPTOJS_BUILTIN) == 22387 and "\r" not in ap.APP_CRYPTOJS_BUILTIN

    # the file text (what a source guard sees) agrees with the imported constant
    source = (ROOT / "validator" / "app_profiles.py").read_text(encoding="utf-8")
    found = re.search(r'APP_CRYPTOJS_BUILTIN = r"""\n(.*?)\n"""', source, re.S)
    assert found and found.group(1) == ap.APP_CRYPTOJS_BUILTIN

    swift = REPO_ROOT / "Readori" / "Core" / "Engine" / "JSEngineCryptoJS.swift"
    if swift.is_file():
        match = re.search(
            r'static let builtinSource: String = #"""\n(.*?)\n"""#',
            swift.read_text(encoding="utf-8").replace("\r\n", "\n"),
            re.S,
        )
        assert match is not None and match.group(1) == ap.APP_CRYPTOJS_BUILTIN


def test_python_crypto_natives_match_openssl_vectors() -> None:
    key = _hex("0123456789abcdef")
    iv = _hex("abcdef0123456789")
    padded = _hex("Message") + "09" * 9
    assert len(padded) == 32
    cbc = ap.cryptojs_cipher_hex("e", "AES", "CBC", key, iv, padded)
    assert base64.b64encode(bytes.fromhex(cbc)).decode() == "xjStDeDPpBHzGy+poB0qYA=="
    assert ap.cryptojs_cipher_hex("d", "AES", "CBC", key, iv, cbc) == padded
    ecb = ap.cryptojs_cipher_hex("e", "AES", "ECB", key, "", padded)
    assert base64.b64encode(bytes.fromhex(ecb)).decode() == "QJqzt7G2zKZoYw4+fOUUnA=="

    des_key = _hex("12345678")
    des = ap.cryptojs_cipher_hex("e", "DES", "CBC", des_key, des_key, _hex("Message") + "01")
    assert base64.b64encode(bytes.fromhex(des)).decode() == "dg70b6zDmjU="
    assert ap.cryptojs_cipher_hex("d", "DES", "CBC", des_key, des_key, des) == _hex("Message") + "01"
    assert ap.cryptojs_cipher_hex("e", "DES", "CTR", des_key, des_key, "00" * 8) == "!unsupported mode"
    tdes_key = _hex("012345678901234567890123")
    tdes = ap.cryptojs_cipher_hex("e", "3DES", "ECB", tdes_key, "", "00" * 8)
    assert len(tdes) == 16 and ap.cryptojs_cipher_hex("d", "3DES", "ECB", tdes_key, "", tdes) == "00" * 8

    # stream modes accept unaligned input and round-trip; short IV is zero padded
    for mode in ("CFB", "OFB", "CTR"):
        encrypted = ap.cryptojs_cipher_hex("e", "AES", mode, key, "aa", _hex("Message"))
        assert len(encrypted) == 14
        assert ap.cryptojs_cipher_hex("d", "AES", mode, key, "aa", encrypted) == _hex("Message")

    assert ap.cryptojs_cipher_hex("e", "AES", "CBC", "0102030405", iv, padded) == "!Invalid key length"
    assert ap.cryptojs_cipher_hex("e", "AES", "CBC", key, iv, _hex("Message")) == "!data not block aligned"
    assert ap.cryptojs_cipher_hex("e", "AES", "GCM", key, iv, padded) == "!unsupported mode"
    assert ap.cryptojs_cipher_hex("e", "RC4", "CBC", key, iv, padded) == "!unsupported algorithm"
    assert ap.cryptojs_cipher_hex("e", "AES", "CBC", "zz", iv, padded) == "!invalid hex"
    assert ap.cryptojs_cipher_hex("e", "AES", "CBC", key, iv, "") == ""

    assert ap.cryptojs_digest_hex("MD5", _hex("Message")) == "4c2a8fe7eaf24721cc7a9f0175115bd4"
    assert ap.cryptojs_digest_hex("sha-256", _hex("Message")) == hashlib.sha256(b"Message").hexdigest()
    assert ap.cryptojs_digest_hex("CRC32", "00") == "!unsupported algorithm"
    assert ap.cryptojs_digest_hex("MD5", "0") == "!invalid hex"
    mac = ap.cryptojs_hmac_hex("SHA256", _hex("key"), _hex("Message"))
    assert mac == hmac.new(b"key", b"Message", hashlib.sha256).hexdigest()
    assert mac.startswith("d3c76ce0") and mac.endswith("1b49")

    assert len(ap.cryptojs_random_hex(16)) == 32
    assert ap.cryptojs_random_hex(0) == "" and ap.cryptojs_random_hex(1025) == "!invalid length"
    assert ap.cryptojs_pbkdf2_hex("SHA256", _hex("pw"), _hex("salt"), 2, 20) == hashlib.pbkdf2_hmac(
        "sha256", b"pw", b"salt", 2, 20
    ).hex()
    assert ap.cryptojs_pbkdf2_hex("MD5", _hex("pw"), _hex("salt"), 2, 20) == "!unsupported hasher"
    assert ap.cryptojs_pbkdf2_hex("SHA1", _hex("pw"), _hex("salt"), 2, 0) == "!invalid key size"


def test_app_globals_reference_functions() -> None:
    """JSEngine.webBtoa / webAtob: byte strings like a browser; text above 0xFF is encoded as UTF-8 instead of failing."""
    assert ap.app_btoa("你") == "5L2g" and ap.app_btoa("\xe4\xff") == "5P8="
    assert ap.app_atob("5L2g") == "\xe4\xbd\xa0"
    assert ap.app_atob("5L2") == "\xe4\xbd" and ap.app_atob("5L2g\n") == "\xe4\xbd\xa0"  # missing padding, whitespace
    assert ap.app_atob("/w==") == "\xff"
    assert ap.app_atob("###") == "###" and ap.app_atob("") == "" and ap.app_atob("你") == "你"
    assert ap.app_md5("Message") == "4c2a8fe7eaf24721cc7a9f0175115bd4"
    sha = ap.app_sha256("Message")
    assert sha.startswith("2f77668a") and sha.endswith("2f91")


def test_verdict() -> None:
    assert ap.app_verdict({}, True) == "pass"
    assert ap.app_verdict({"failureReason": "request timeout"}, False) == "timeout"
    suppressed = {"failureReason": "js error", "suppressedInteractions": ["startBrowserAwait"], "failureBeforeInteraction": False}
    assert ap.app_verdict(suppressed, False) == "needsInteraction"
    assert ap.app_verdict({**suppressed, "failureBeforeInteraction": True}, False) == "invalid"
    assert ap.app_verdict({**suppressed, "failureReason": "timeout"}, False) == "timeout"


def test_pass_tag() -> None:
    assert ap.VALIDATED_PASS_TAG == "✅ 完整验证通过（书籍+详情+目录+正文）"
