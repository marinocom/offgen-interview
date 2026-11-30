"""Turn a .pptx into the slide model.

The hard part is not reading boxes, it's resolving *effective* text properties. In OOXML a
run's font size is usually not on the run. It is inherited along this chain:

    run rPr  ->  paragraph pPr/defRPr  ->  shape lstStyle  ->  layout placeholder
             ->  master placeholder    ->  master txStyles (title/body/other)  ->  18 pt

A checker that falls back to "default 18pt" for placeholders will measure the wrong text, so
we walk the chain explicitly (`_resolve_size`). The same goes for insets, anchor and autofit.
"""
from __future__ import annotations

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE, PP_PLACEHOLDER
from pptx.oxml.ns import qn

from .geometry import EMU_PER_PT, Rect
from .model import Deck, Element, Kind, Paragraph, Role, Slide

DEFAULT_SIZE_PT = 18.0
DEFAULT_INSETS_EMU = (91440, 45720, 91440, 45720)  # OOXML defaults: 0.1in l/r, 0.05in t/b
ANCHORS = {"t": "top", "ctr": "middle", "b": "bottom"}

TITLE_TYPES = {PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE, PP_PLACEHOLDER.VERTICAL_TITLE}
FOOTER_TYPES = {PP_PLACEHOLDER.FOOTER, PP_PLACEHOLDER.SLIDE_NUMBER, PP_PLACEHOLDER.DATE}


def pt(emu) -> float:
    return (emu or 0) / EMU_PER_PT


# ---------------------------------------------------------------- inheritance helpers
def _ph_type(shape):
    try:
        return shape.placeholder_format.type if shape.is_placeholder else None
    except ValueError:
        return None


def _inherited_shapes(shape, slide):
    """Layout placeholder, then master placeholder, that this placeholder inherits from."""
    if not getattr(shape, "is_placeholder", False):
        return []
    chain = []
    idx, ptype = shape.placeholder_format.idx, _ph_type(shape)
    layout = slide.slide_layout
    for container in (layout, layout.slide_master):
        match = None
        for ph in container.placeholders:
            if ph.placeholder_format.idx == idx and idx != 0:
                match = ph
                break
        if match is None:  # titles are matched by type
            for ph in container.placeholders:
                if _ph_type(ph) == ptype or (ptype in TITLE_TYPES and _ph_type(ph) in TITLE_TYPES):
                    match = ph
                    break
        if match is not None:
            chain.append(match)
    return chain


def _lst_style_size(txBody, level: int) -> float | None:
    if txBody is None:
        return None
    lst = txBody.find(qn("a:lstStyle"))
    if lst is None:
        return None
    lvl = lst.find(qn(f"a:lvl{level + 1}pPr"))
    if lvl is not None:
        d = lvl.find(qn("a:defRPr"))
        if d is not None and d.get("sz"):
            return int(d.get("sz")) / 100
    return None


def _master_style_size(slide, shape, level: int) -> float | None:
    ptype = _ph_type(shape)
    style = "p:titleStyle" if ptype in TITLE_TYPES else "p:bodyStyle" if ptype is not None else "p:otherStyle"
    tx = slide.slide_layout.slide_master.element.find(qn("p:txStyles"))
    if tx is None or tx.find(qn(style)) is None:
        return None
    lvl = tx.find(qn(style)).find(qn(f"a:lvl{level + 1}pPr"))
    d = lvl.find(qn("a:defRPr")) if lvl is not None else None
    return int(d.get("sz")) / 100 if d is not None and d.get("sz") else None


def _lst_style_algn(txBody, level: int) -> str | None:
    if txBody is None or txBody.find(qn("a:lstStyle")) is None:
        return None
    lvl = txBody.find(qn("a:lstStyle")).find(qn(f"a:lvl{level + 1}pPr"))
    return lvl.get("algn") if lvl is not None else None


def _resolve_align(para, shape, slide, level) -> str:
    """Horizontal alignment matters: centred titles put their ink in a very different place."""
    pPr = para._p.find(qn("a:pPr"))
    algn = pPr.get("algn") if pPr is not None else None
    if algn is None:
        for s in [shape, *_inherited_shapes(shape, slide)]:
            algn = _lst_style_algn(s._element.find(qn("p:txBody")), level)
            if algn:
                break
    if algn is None and _ph_type(shape) is not None:
        ptype = _ph_type(shape)
        style = "p:titleStyle" if ptype in TITLE_TYPES else "p:bodyStyle"
        tx = slide.slide_layout.slide_master.element.find(qn("p:txStyles"))
        st = tx.find(qn(style)) if tx is not None else None
        lvl = st.find(qn(f"a:lvl{level + 1}pPr")) if st is not None else None
        algn = lvl.get("algn") if lvl is not None else None
    return {"ctr": "center", "r": "right", "just": "left"}.get(algn or "l", "left")


def _resolve_size(run_sizes, para, shape, slide, level) -> float:
    if run_sizes:
        return max(run_sizes)
    if para.font.size:
        return para.font.size.pt
    own = _lst_style_size(shape._element.find(qn("p:txBody")), level)
    if own:
        return own
    for parent in _inherited_shapes(shape, slide):
        body = parent._element.find(qn("p:txBody"))
        s = _lst_style_size(body, level)
        if s:
            return s
        if body is not None:  # sizes written directly on the layout's sample paragraphs
            for r in body.iter(qn("a:rPr")):
                if r.get("sz"):
                    return int(r.get("sz")) / 100
    return _master_style_size(slide, shape, level) or DEFAULT_SIZE_PT


def _body_pr(shape, slide):
    """bodyPr of the shape and of everything it inherits from (most specific first)."""
    out = []
    for s in [shape, *_inherited_shapes(shape, slide)]:
        tb = s._element.find(qn("p:txBody"))
        bp = tb.find(qn("a:bodyPr")) if tb is not None else None
        if bp is not None:
            out.append(bp)
    return out


def _first_attr(bodyprs, attr, default=None):
    for bp in bodyprs:
        if bp.get(attr) is not None:
            return bp.get(attr)
    return default


# ---------------------------------------------------------------- shape -> Element
def _role(shape, ptype) -> Role:
    name = shape.name.lower()
    if "subtitle" in name or ptype == PP_PLACEHOLDER.SUBTITLE:
        return Role.BODY
    if ptype in TITLE_TYPES or name.startswith("title"):
        return Role.TITLE
    if ptype in FOOTER_TYPES or any(k in name for k in ("footer", "slide number", "page number")):
        return Role.FOOTER
    if "logo" in name:
        return Role.LOGO
    if any(k in name for k in ("source", "caption", "label")):
        return Role.CAPTION
    return Role.BODY if shape.has_text_frame else Role.OTHER


def _locked(shape) -> bool:
    """Offgen-style lockable elements: we honour <a:spLocks noMove/noResize> and a name tag."""
    if "[locked]" in shape.name.lower():
        return True
    for locks in shape._element.iter(qn("a:spLocks"), qn("a:picLocks")):
        if locks.get("noMove") == "1" or locks.get("noResize") == "1":
            return True
    return False


def _filled(shape) -> bool:
    try:
        return shape.fill.type is not None and shape.fill.type != 5  # 5 = MSO_FILL.BACKGROUND
    except (AttributeError, TypeError, NotImplementedError):
        return False


def _paragraphs(shape, slide, font_scale: float) -> list[Paragraph]:
    out = []
    for para in shape.text_frame.paragraphs:
        level = para.level
        sizes = [r.font.size.pt for r in para.runs if r.font.size]
        size = _resolve_size(sizes, para, shape, slide, level) * font_scale
        font = next((r.font.name for r in para.runs if r.font.name), None) or para.font.name or "Calibri"
        bold = any(r.font.bold for r in para.runs) or bool(para.font.bold)
        pPr = para._p.find(qn("a:pPr"))
        bullet = pPr is not None and pPr.find(qn("a:buChar")) is not None
        if _ph_type(shape) in (PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT) and not (
                pPr is not None and pPr.find(qn("a:buNone")) is not None):
            bullet = True  # body placeholders are bulleted by the master unless switched off
        out.append(Paragraph(para.text, round(size, 2), font, bold, level, bullet,
                             _resolve_align(para, shape, slide, level)))
    return out


def _element(shape, slide, z, offset=(0.0, 0.0), scale=(1.0, 1.0), in_group=False) -> Element | None:
    ox, oy = offset
    sx, sy = scale
    if shape.left is None:  # placeholder that inherits its position from the layout
        parents = _inherited_shapes(shape, slide)
        src = next((p for p in parents if p.left is not None), None)
        if src is None:
            return None
        x, y, w, h = src.left, src.top, src.width, src.height
    else:
        x, y, w, h = shape.left, shape.top, shape.width, shape.height
    rect = Rect(ox + pt(x) * sx, oy + pt(y) * sy, pt(w) * sx, pt(h) * sy)
    ptype = _ph_type(shape)

    if shape.shape_type == MSO_SHAPE_TYPE.PICTURE or (ptype == PP_PLACEHOLDER.PICTURE and not shape.has_text_frame):
        kind = Kind.PICTURE
    elif getattr(shape, "has_chart", False) and shape.has_chart:
        kind = Kind.CHART
    elif getattr(shape, "has_table", False) and shape.has_table:
        kind = Kind.TABLE
    elif shape.has_text_frame and shape.text_frame.text.strip():
        kind = Kind.TEXT
    elif shape.has_text_frame and ptype is not None:
        return None  # empty placeholder: shows "Click to add text" in edit mode only
    else:
        kind = Kind.SHAPE

    el = Element(id=shape.shape_id, name=shape.name, kind=kind, rect=rect, role=_role(shape, ptype),
                 z=z, filled=_filled(shape) if kind in (Kind.SHAPE, Kind.TEXT) else False,
                 locked=_locked(shape), editable=not in_group)
    if kind == Kind.PICTURE and "logo" in shape.name.lower():
        el.role = Role.LOGO

    if kind == Kind.TEXT:
        bps = _body_pr(shape, slide)
        ins = [int(_first_attr(bps, a, d)) for a, d in zip(("lIns", "tIns", "rIns", "bIns"), DEFAULT_INSETS_EMU)]
        el.insets = tuple(pt(v) for v in ins)
        el.anchor = ANCHORS.get(_first_attr(bps, "anchor", "t"), "top")
        el.wrap = _first_attr(bps, "wrap", "square") != "none"
        scale_txt = 1.0
        for bp in bps[:1]:
            if bp.find(qn("a:spAutoFit")) is not None:
                el.autofit = "shape"
            na = bp.find(qn("a:normAutofit"))
            if na is not None:
                el.autofit = "normal"
                scale_txt = int(na.get("fontScale", "100000")) / 100000
        el.paragraphs = _paragraphs(shape, slide, scale_txt)
        el.base_size_pt = max((p.size_pt for p in el.paragraphs), default=None)
    return el


def _walk(shapes, slide, out, offset=(0.0, 0.0), scale=(1.0, 1.0), in_group=False):
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            # Map child coordinates (chOff/chExt) into slide space.
            xfrm = shape._element.grpSpPr.find(qn("a:xfrm"))
            ch_off, ch_ext = xfrm.find(qn("a:chOff")), xfrm.find(qn("a:chExt"))
            gsx = shape.width / int(ch_ext.get("cx")) if ch_ext is not None and int(ch_ext.get("cx")) else 1.0
            gsy = shape.height / int(ch_ext.get("cy")) if ch_ext is not None and int(ch_ext.get("cy")) else 1.0
            cx = int(ch_off.get("x")) if ch_off is not None else 0
            cy = int(ch_off.get("y")) if ch_off is not None else 0
            gx = offset[0] + (pt(shape.left) - pt(cx) * gsx) * scale[0]
            gy = offset[1] + (pt(shape.top) - pt(cy) * gsy) * scale[1]
            _walk(shape.shapes, slide, out, (gx, gy), (scale[0] * gsx, scale[1] * gsy), True)
            continue
        el = _element(shape, slide, len(out), offset, scale, in_group)
        if el is not None:
            out.append(el)


def load_deck(path: str) -> Deck:
    prs = Presentation(path)
    W, H = pt(prs.slide_width), pt(prs.slide_height)
    slides = []
    for i, s in enumerate(prs.slides):
        els: list[Element] = []
        _walk(s.shapes, s, els)
        slides.append(Slide(index=i, width=W, height=H, elements=els, source_index=i))
    return Deck(slides=slides, width=W, height=H, source_path=path)
