"""Write the repaired model back into the original .pptx.

We edit the original file in place (geometry, font sizes, text) rather than regenerating it,
so everything we don't model (themes, effects, animations, notes, alt text) survives untouched.
"""
from __future__ import annotations

import copy

from pptx import Presentation
from pptx.oxml.ns import qn
from pptx.util import Emu, Pt

from .geometry import EMU_PER_PT
from .model import Deck, Element, Slide
from .parse import load_deck

R_EMBED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"


def _shape_by_id(pptx_slide, shape_id):
    for sh in pptx_slide.shapes:
        if sh.shape_id == shape_id:
            return sh
    return None


def _sync(shape, el: Element, orig: Element | None, drop_from_start: bool):
    if orig is None or el.rect != orig.rect:
        shape.left, shape.top = Emu(round(el.rect.x * EMU_PER_PT)), Emu(round(el.rect.y * EMU_PER_PT))
        shape.width, shape.height = Emu(round(el.rect.w * EMU_PER_PT)), Emu(round(el.rect.h * EMU_PER_PT))
    if not el.paragraphs or not shape.has_text_frame:
        return
    tf = shape.text_frame
    xml_paras = list(tf.paragraphs)
    extra = len(xml_paras) - len(el.paragraphs)
    if extra > 0:  # paragraphs moved to/from a continuation slide
        doomed = xml_paras[:extra] if drop_from_start else xml_paras[len(el.paragraphs):]
        for p in doomed:
            p._p.getparent().remove(p._p)
        xml_paras = list(tf.paragraphs)
        orig_paras = (orig.paragraphs[extra:] if drop_from_start else orig.paragraphs[:len(el.paragraphs)]) if orig else None
    else:
        orig_paras = orig.paragraphs if orig else None

    wrote_sizes = False
    for i, (p_xml, p) in enumerate(zip(xml_paras, el.paragraphs)):
        o = orig_paras[i] if orig_paras else None
        if o is None or p.text != o.text:
            runs = p_xml.runs
            if runs:
                runs[0].text = p.text
                for r in runs[1:]:
                    r._r.getparent().remove(r._r)
            else:
                p_xml.text = p.text
        if o is None or abs(p.size_pt - o.size_pt) > 0.01:
            for r in p_xml.runs:
                r.font.size = Pt(p.size_pt)
            wrote_sizes = True
    if wrote_sizes:  # sizes are now explicit; a stale autofit scale would shrink them twice
        bp = tf._txBody.find(qn("a:bodyPr"))
        na = bp.find(qn("a:normAutofit")) if bp is not None else None
        if na is not None:
            na.attrib.pop("fontScale", None)
            na.attrib.pop("lnSpcReduction", None)


def _clone_slide(prs, src):
    """New slide with the same layout, emptied of auto-created placeholders."""
    new = prs.slides.add_slide(src.slide_layout)
    for ph in list(new.placeholders):
        ph._element.getparent().remove(ph._element)
    return new


def _copy_shape(src_slide, dst_slide, shape):
    el = copy.deepcopy(shape._element)
    for blip in el.iter(qn("a:blip")):  # pictures: re-point the image relationship
        rid = blip.get(R_EMBED)
        if rid:
            rel = src_slide.part.rels[rid]
            blip.set(R_EMBED, dst_slide.part.relate_to(rel._target, rel.reltype))
    dst_slide.shapes._spTree.append(el)


def save_deck(deck: Deck, source_path: str, out_path: str) -> None:
    prs = Presentation(source_path)
    original = load_deck(source_path)
    src_slides = list(prs.slides)
    order = []
    for s in deck.slides:
        if s.source_index is not None:
            ps = src_slides[s.source_index]
            orig = original.slides[s.source_index]
            for el in s.elements:
                sh = _shape_by_id(ps, el.id)
                if sh is not None and el.editable:
                    _sync(sh, el, next((o for o in orig.elements if o.id == el.id), None), False)
        else:
            src = src_slides[s.continuation_of]
            orig = original.slides[s.continuation_of]
            ps = _clone_slide(prs, src)
            for el in s.elements:
                sh = _shape_by_id(src, el.id)
                if sh is None:
                    continue
                _copy_shape(src, ps, sh)
                new_sh = list(ps.shapes)[-1]
                _sync(new_sh, el, next((o for o in orig.elements if o.id == el.id), None), True)
        order.append(ps)

    # Put slides in the agent's order (continuations right after their parent).
    sld_ids = prs.slides._sldIdLst
    by_part = {sid.rId: sid for sid in sld_ids}
    ids = []
    for ps in order:
        for rid, sid in by_part.items():
            if prs.part.related_part(rid) is ps.part:
                ids.append(sid)
                break
    for sid in list(sld_ids):
        sld_ids.remove(sid)
    for sid in ids:
        sld_ids.append(sid)
    prs.save(out_path)
