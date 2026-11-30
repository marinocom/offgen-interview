from slidefix.detect import IssueKind, detect


def kinds(slide):
    return {i.kind for i in detect(slide).issues}


def test_placeholder_font_size_is_inherited_from_master(deck):
    title = next(e for e in deck.slides[0].elements if e.role.value == "title")
    assert title.paragraphs[0].size_pt == 44.0       # not the 18pt default
    assert title.paragraphs[0].align == "center"
    assert title.anchor == "middle"


def test_locks_are_read(deck):
    footer = next(e for e in deck.slides[0].elements if e.name == "Footer")
    logo = next(e for e in deck.slides[0].elements if e.name == "Logo")
    assert footer.locked and logo.locked


def test_clean_reference_has_no_issues(deck):
    assert detect(deck.slides[0]).issues == []


def test_box_overlap_without_ink_overlap_and_callouts_are_not_flagged(deck):
    # slide 5: two text *boxes* overlap heavily, text sits on a filled callout, autoshape with text
    assert detect(deck.slides[4]).issues == []


def test_figure2_defects(deck):
    issues = detect(deck.slides[1]).issues
    pairs = {(i.kind, frozenset(deck.slides[1].get(e).name for e in i.element_ids)) for i in issues}
    assert (IssueKind.TEXT_OBJECT_OVERLAP, frozenset({"Source label", "Revenue chart"})) in pairs
    assert (IssueKind.TEXT_OBJECT_OVERLAP, frozenset({"Body", "Revenue chart"})) in pairs
    assert (IssueKind.TEXT_OBJECT_OVERLAP, frozenset({"Footer", "Logo"})) in pairs


def test_long_title(deck):
    k = kinds(deck.slides[2])
    assert {IssueKind.TEXT_OVERLAP, IssueKind.TEXT_OVERFLOW, IssueKind.OFF_SLIDE} <= k


def test_overflow_into_banner(deck):
    assert IssueKind.TEXT_OVERLAP in kinds(deck.slides[5])


def test_severity_is_bounded_and_sorted(deck):
    for s in deck.slides:
        sev = [i.severity for i in detect(s).issues]
        assert all(0 <= x <= 1 for x in sev) and sev == sorted(sev, reverse=True)
