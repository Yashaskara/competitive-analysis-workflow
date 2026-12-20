from app.logging_setup import redact


def test_redaction():
    line = "Authorization: Bearer cak_abcdefghijklmnopqrstuvwxyz refresh_token=1//0gabc ya29.secret code=4/xyz sk-ant-api03-zzz"
    out = redact(line)
    for secret in ("cak_abcdefghijklmnopqrstuvwxyz", "1//0gabc", "ya29.secret", "4/xyz", "sk-ant-api03-zzz"):
        assert secret not in out
