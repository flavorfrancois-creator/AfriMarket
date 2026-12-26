import totp


def test_rfc6238_vector():
    # RFC 6238 SHA1 test vector: secret "12345678901234567890", T=59 -> 94287082 (8 digits)
    import base64
    s = base64.b32encode(b"12345678901234567890").decode()
    assert totp.code_at(s, 59, digits=8) == "94287082"


def test_verify_window():
    s = totp.new_secret()
    assert totp.verify_code(s, totp.code_at(s, 1000), now=1000)
    assert totp.verify_code(s, totp.code_at(s, 970), now=1000)
    assert not totp.verify_code(s, totp.code_at(s, 700), now=1000)
    assert not totp.verify_code(s, "", now=1000)
