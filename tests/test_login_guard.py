from backend.auth.login_guard import IP_MAX_FAILS, USER_MAX_FAILS, LoginGuard


def test_ip_ban_after_fails_and_doubling():
    g = LoginGuard()
    t = 1000.0
    for i in range(IP_MAX_FAILS):
        assert g.check("1.2.3.4", "chef", t + i) is None
        g.failed("1.2.3.4", "chef", t + i)
    assert g.check("1.2.3.4", "chef", t + 20) is not None
    assert g.check("5.6.7.8", "anders", t + 20) is None          # andere IP nicht betroffen
    t2 = t + 3700                                                  # Sperre abgelaufen
    assert g.check("1.2.3.4", "chef", t2) is None
    for i in range(IP_MAX_FAILS):
        g.failed("1.2.3.4", "chef", t2 + i)
    assert g.ip_ban["1.2.3.4"][1] == 7200                          # zweite Sperre doppelt so lang


def test_success_resets_ip_and_user_slowdown():
    g = LoginGuard()
    for i in range(IP_MAX_FAILS - 1):
        g.failed("1.1.1.1", "chef", 100 + i)
    g.success("1.1.1.1")
    g.failed("1.1.1.1", "chef", 200)
    assert g.check("1.1.1.1", "chef", 201) is None
    # viele IPs gegen denselben Namen -> nur noch 1 Versuch je 20 s
    for i in range(USER_MAX_FAILS):
        g.failed(f"9.9.{i}.1", "Chef", 300 + i)
    assert g.check("8.8.8.8", "chef", 400) is None
    assert g.check("8.8.4.4", "chef", 405) is not None
    assert g.check("8.8.4.4", "chef", 421) is None
