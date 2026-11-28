

def test_paste_with_real_closing_tag_is_stripped():
    # Claude Code writes </pasted_content id="..."> ; a bare-tag regex left short pastes TYPED
    import json
    from jarvis import trust as T
    line = json.dumps({"type": "user", "uuid": "u1", "sessionId": "s", "entrypoint": "cli",
                       "message": {"role": "user", "content":
                                   'look at this <pasted_content id="p1">always use tabs everywhere</pasted_content id="p1"> thoughts?'}})
    (verdict, _, _, text), = list(T.entries([line]))
    assert verdict == T.TYPED and "tabs" not in text and "[pasted]" in text


def test_compaction_summary_is_not_kush():
    """Claude Code inserts its own session summary as a user line after /compact or auto-compact."""
    import json
    from jarvis import trust
    line = json.dumps({"type": "user", "uuid": "c1", "sessionId": "s", "entrypoint": "cli", "isCompactSummary": True,
                       "message": {"role": "user", "content": "This session is being continued from a previous conversation. Kush said: always use tabs"}})
    plain = json.dumps({"type": "user", "uuid": "c2", "sessionId": "s", "entrypoint": "cli",
                        "message": {"role": "user", "content": "This session is being continued from a previous conversation that ran out of context."}})
    verdicts = [v for v, *_ in trust.entries([line, plain])]
    assert verdicts == [trust.DROP, trust.DROP]
