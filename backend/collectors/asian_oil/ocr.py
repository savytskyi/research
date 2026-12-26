"""Local macOS Vision OCR with page coordinates; no remote document service."""

import ctypes as C
from functools import cache
import platform
import sys

P = C.c_void_p


@cache
def _objc():
    if sys.platform != "darwin":
        raise ImportError("Scanned PPAC OCR requires macOS Vision on this installation")
    O = C.CDLL("/usr/lib/libobjc.A.dylib")
    C.CDLL("/System/Library/Frameworks/Foundation.framework/Foundation")
    C.CDLL("/System/Library/Frameworks/Vision.framework/Vision")
    O.objc_getClass.argtypes = [C.c_char_p]
    O.objc_getClass.restype = P
    O.sel_registerName.argtypes = [C.c_char_p]
    O.sel_registerName.restype = P

    address = C.cast(O.objc_msgSend, P).value
    # x86_64 returns structs over 16 bytes (CGRect) through objc_msgSend_stret; arm64 has no stret variant.
    stret = (
        C.cast(O.objc_msgSend_stret, P).value
        if platform.machine() == "x86_64"
        else address
    )
    return O, address, stret


def cls(name):
    O, _, _ = _objc()
    return O.objc_getClass(name.encode())


def call(obj, sel, types=(), args=(), restype=P):
    O, address, stret = _objc()
    target = (
        stret
        if restype is not None
        and issubclass(restype, C.Structure)
        and C.sizeof(restype) > 16
        else address
    )
    return C.CFUNCTYPE(restype, P, P, *types)(target)(
        obj, O.sel_registerName(sel.encode()), *args
    )


def ocr(data=None, image=None):
    pool = call(cls("NSAutoreleasePool"), "new")
    if image:
        handler = call(
            call(cls("VNImageRequestHandler"), "alloc"),
            "initWithCGImage:options:",
            (P, P),
            (image, None),
        )
    else:
        buf = C.create_string_buffer(data)
        ns = call(
            cls("NSData"),
            "dataWithBytes:length:",
            (P, C.c_size_t),
            (C.cast(buf, P), len(data)),
        )
        handler = call(
            call(cls("VNImageRequestHandler"), "alloc"),
            "initWithData:options:",
            (P, P),
            (ns, None),
        )
    req = call(cls("VNRecognizeTextRequest"), "new")
    call(req, "setUsesCPUOnly:", (C.c_bool,), (True,), None)
    call(req, "setRecognitionLevel:", (C.c_long,), (0,), None)
    arr = call(cls("NSArray"), "arrayWithObject:", (P,), (req,))
    error = P()
    ok = call(
        handler,
        "performRequests:error:",
        (P, C.POINTER(P)),
        (arr, C.byref(error)),
        C.c_bool,
    )
    if not ok:
        message = (
            call(call(error, "localizedDescription"), "UTF8String", restype=C.c_char_p)
            if error.value
            else None
        )
        call(req, "release", restype=None)
        call(handler, "release", restype=None)
        call(pool, "drain", restype=None)
        raise RuntimeError(
            message.decode()
            if message
            else "macOS Vision OCR unavailable in this execution environment"
        )
    res = call(req, "results")
    count = call(res, "count", restype=C.c_size_t)
    lines = []
    for i in range(count):
        obs = call(res, "objectAtIndex:", (C.c_size_t,), (i,))
        cand = call(obs, "topCandidates:", (C.c_size_t,), (1,))
        best = call(cand, "objectAtIndex:", (C.c_size_t,), (0,))
        txt = call(best, "string")
        line = call(txt, "UTF8String", restype=C.c_char_p).decode()
        confidence = call(best, "confidence", restype=C.c_float)
        bounds = call(obs, "boundingBox", restype=Rect)
        lines.append(
            {
                "text": line,
                "confidence": confidence,
                "x": bounds.origin.x,
                "y": bounds.origin.y,
                "width": bounds.size.width,
                "height": bounds.size.height,
            }
        )
    call(req, "release", restype=None)
    call(handler, "release", restype=None)
    call(pool, "drain", restype=None)
    return lines


class Point(C.Structure):
    _fields_ = [("x", C.c_double), ("y", C.c_double)]


class Size(C.Structure):
    _fields_ = [("width", C.c_double), ("height", C.c_double)]


class Rect(C.Structure):
    _fields_ = [("origin", Point), ("size", Size)]


def api(lib, name, ret, args):
    f = getattr(lib, name)
    f.restype = ret
    f.argtypes = args
    return f


def pages_ocr(content, pages, render_scale=2):
    _objc()  # Check platform support before loading the PDF frameworks.
    G = C.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    F = C.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")

    pdfdata = api(F, "CFDataCreate", P, [P, P, C.c_long])
    provider = api(G, "CGDataProviderCreateWithCFData", P, [P])
    document = api(G, "CGPDFDocumentCreateWithProvider", P, [P])
    getpage = api(G, "CGPDFDocumentGetPage", P, [P, C.c_size_t])
    box = api(G, "CGPDFPageGetBoxRect", Rect, [P, C.c_int])
    color = api(G, "CGColorSpaceCreateDeviceRGB", P, [])
    context = api(
        G,
        "CGBitmapContextCreate",
        P,
        [P, C.c_size_t, C.c_size_t, C.c_size_t, C.c_size_t, P, C.c_uint32],
    )
    scale = api(G, "CGContextScaleCTM", None, [P, C.c_double, C.c_double])
    fill = api(
        G,
        "CGContextSetRGBFillColor",
        None,
        [P, C.c_double, C.c_double, C.c_double, C.c_double],
    )
    rectfill = api(G, "CGContextFillRect", None, [P, Rect])
    draw = api(G, "CGContextDrawPDFPage", None, [P, P])
    createimage = api(G, "CGBitmapContextCreateImage", P, [P])
    release = api(F, "CFRelease", None, [P])
    buf = C.create_string_buffer(content)
    data = pdfdata(None, C.cast(buf, P), len(content))
    prov = provider(data)
    doc = document(prov)
    cs = color()
    try:
        for index in pages:
            page = getpage(doc, index + 1)
            if not page:
                break
            bounds = box(page, 0)
            w = int(bounds.size.width * render_scale)
            h = int(bounds.size.height * render_scale)
            ctx = context(None, w, h, 8, w * 4, cs, 1)
            fill(ctx, 1, 1, 1, 1)
            rectfill(ctx, Rect(Point(0, 0), Size(w, h)))
            scale(ctx, render_scale, render_scale)
            draw(ctx, page)
            im = createimage(ctx)
            try:
                yield index, ocr(image=im)
            finally:
                release(im)
                release(ctx)
    finally:
        for p in (doc, prov, data, cs):
            release(p)
