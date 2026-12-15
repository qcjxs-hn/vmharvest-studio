"""Local, on-demand OCR for testing result-field rules against a Studio sample."""
import re
import threading
import unicodedata

_engine = None
_engine_lock = threading.Lock()


def recognized_lines(area):
    global _engine
    import numpy as np
    from rapidocr import RapidOCR
    with _engine_lock:
        if _engine is None:
            _engine = RapidOCR()
        result = _engine(np.asarray(area.convert("RGB")))
    lines = []
    if result.boxes is not None and result.txts is not None:
        for box,text in zip(result.boxes,result.txts):
            coords = list(zip(*box))
            lines.append((min(coords[1]),min(coords[0]),max(coords[1]),max(coords[0]),text.strip()))
    return sorted(lines)


def recognize(area, kind):
    lines = recognized_lines(area)
    if kind == "integer":
        for top,left,bottom,right,text in lines:
            number = re.search(r"[-+]?[0-9]+",unicodedata.normalize("NFKC",text))
            if number:
                value = number.group()
                for t,l,b,r,text in lines:
                    other = unicodedata.normalize("NFKC",text).strip()
                    if (len(other)>len(value) and other.startswith(value) and re.fullmatch(r"[-+]?[0-9]+",other)
                            and max(left,l)<min(right,r) and max(top,t)<min(bottom,b)):
                        return other
                return value
        return ""
    return " ".join(row[-1] for row in lines if row[-1])


def text_matches(actual, condition):
    def norm(value):
        return "".join(unicodedata.normalize("NFKC", value).lower().split())
    actual = norm(actual)
    terms = [norm(term) for term in condition["terms"]]
    if not actual or not terms or not all(terms):
        return False
    mode = condition["match"]
    if mode == "exact":
        return actual in terms
    if mode == "all_words":
        return all(t in actual for t in terms)
    if mode == "none":
        return not any(t in actual for t in terms)
    return any(t in actual for t in terms)


def cell_crop(image, box):
    if not box:
        return image
    l,t,r,b = box
    w,h = image.size
    return image.crop((l*w//1000,t*h//1000,(r*w+999)//1000,(b*h+999)//1000))


def preview(image, items, kind, visual_hits, cancelled, read=recognize):
    rows,cols = items["rows"],items["columns"]
    w,h = image.size
    combine = all if items["combine"] == "all" else any
    rules = [f for f in items["filters"] if f["type"] == "text"]
    boxes = items.get("textBoxes") or [items.get("textBox")]
    hits,values,details = set(),[],[]
    for y in range(rows):
        for x in range(cols):
            if cancelled.is_set():
                return None
            cell = image.crop((x*w//cols,y*h//rows,(x+1)*w//cols,(y+1)*h//rows))
            key = (y,x)
            checks = [] if visual_hits is None else [key in visual_hits]
            # Match the runtime's short-circuiting; skipped cells have no return OCR.
            observed = []
            for rule in rules:
                if checks and ((combine is all and not all(checks)) or (combine is any and any(checks))):
                    break
                text = read(cell_crop(cell,rule.get("box")),"text")
                observed.append(text or "空")
                checks.append(text_matches(text,rule))
            matched = not checks or combine(checks)
            value = ""
            if matched:
                hits.add(key)
                if items["aggregate"] == "count":
                    value = "1"
                else:
                    parts = [read(cell_crop(cell,b),kind) for b in boxes]
                    if all(parts):
                        value = items.get("separator"," · ").join(parts)
                if value:
                    values.append(value)
            details.append(f"第 {y+1} 行 {x+1} 列　" + ("、".join(observed)+"　" if observed else "") +
                           ((value or "命中，返回区未读全") if matched else "跳过"))
    if items["aggregate"] == "count":
        result = str(len(hits))
    else:
        result = "\n".join(dict.fromkeys(values) if items["aggregate"]=="unique" else values)
    return hits, result, details
