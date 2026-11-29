from uuid import uuid4

from recheck.credentials import delete_key, get_key, save_key


def test_windows_vault_unicode_roundtrip():
    url = "https://recheck-fixture.invalid/" + str(uuid4())
    assert get_key(url) is None
    try:
        save_key(url, "합성-key")
        assert get_key(url) == "합성-key"
        assert get_key(url + "/other") is None
    finally:
        delete_key(url)
    assert get_key(url) is None
