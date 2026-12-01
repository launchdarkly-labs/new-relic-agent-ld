from stage.registry import ERROR, SLOW, V1_OK, V2_OK, RoundTracker, UserRegistry, dot_state


def ev(user, v="v1", o="ok", p=False):
    return {"u": user, "v": v, "o": o, "p": p, "s": 500 if o == "error" else 200}


def test_dot_state():
    assert dot_state(ev("a")) == V1_OK
    assert dot_state(ev("a", "v2")) == V2_OK
    assert dot_state(ev("a", "v2", "slow")) == SLOW
    assert dot_state(ev("a", "v2", "error")) == ERROR


def test_indexes_are_stable_and_only_changes_are_reported():
    reg = UserRegistry()
    assert reg.observe(ev("a")) == (0, V1_OK)
    assert reg.observe(ev("b", "v2")) == (1, V2_OK)
    assert reg.observe(ev("a")) is None
    assert reg.observe(ev("a", "v2", "error")) == (0, ERROR)
    assert reg.index == {"a": 0, "b": 1}
    snap = reg.snapshot()
    assert snap["n"] == 2
    assert [ord(c) for c in snap["s"]] == [ERROR, V2_OK]


def test_registry_caps_users_and_tracks_phones():
    reg = UserRegistry(max_users=2)
    reg.observe(ev("a", p=True))
    reg.observe(ev("b"))
    assert reg.observe(ev("c")) is None
    assert len(reg) == 2
    assert reg.snapshot()["p"] == [0]


def test_registry_ignores_events_without_a_user():
    assert UserRegistry().observe({"v": "v1"}) is None


def test_tracker_counts_only_bad_responses_on_v2():
    t = RoundTracker()
    t.observe(ev("early", "v2", "error"))  # before the round: ignored
    t.begin()
    t.observe(ev("a"))
    t.observe(ev("b", "v2"))
    t.observe(ev("c", "v2", "error"))
    t.observe(ev("c", "v2", "error"))
    t.observe(ev("d", "v2", "slow"))
    t.observe(ev("e", "v1", "slow"))  # slow on the current version does not count
    assert t.counts() == {"active": 5, "affected": 2, "protected": 3, "on_v2": 3}
    t.end()
    t.observe(ev("f", "v2", "error"))
    assert t.counts()["affected"] == 2
