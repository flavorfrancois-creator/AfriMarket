import hardening


def test_rate_limit_blocks_after_limit():
    hardening._hits.clear()
    assert all(hardening.allowed("k", now=100.0, limit=3) for _ in range(3))
    assert not hardening.allowed("k", now=101.0, limit=3)
    assert hardening.allowed("k", now=161.0, limit=3)


def test_cors_origins(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "https://a.x, https://b.x")
    assert hardening.cors_origins() == ["https://a.x", "https://b.x"]
    monkeypatch.delenv("CORS_ORIGINS")
    assert hardening.cors_origins() == ["*"]
