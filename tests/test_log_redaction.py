"""Broker SDK error logs must never write credentials to disk."""

import logging

import logzero

from optionchain.log_redaction import install, redact

LINE = ("Error occurred while making a POST request to https://x/loginByPassword. "
        "Headers: {'Content-type': 'application/json', 'X-PrivateKey': 'abcDEF12'}, "
        "Request: {'clientcode': 'Z1234x', 'password': '9876', 'totp': '123456'}, "
        "Response: {'status': False}")


def test_redact_masks_all_secret_fields():
    out = redact(LINE)
    for secret in ("abcDEF12", "Z1234x", "9876", "123456"):
        assert secret not in out
    assert "loginByPassword" in out and "'password': '***'" in out


def test_logzero_file_output_is_redacted(tmp_path):
    install()
    path = tmp_path / "app.log"
    logzero.logfile(str(path), loglevel=logging.ERROR)
    try:
        logzero.logger.error(LINE)
    finally:
        logzero.logfile(None)
    text = path.read_text()
    assert "9876" not in text and "123456" not in text and "***" in text
