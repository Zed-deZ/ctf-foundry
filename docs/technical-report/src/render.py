"""Vector output from the editable SVG, with a PNG companion for presentations."""
from pathlib import Path
import sys
import gi
import cairo
gi.require_version('Rsvg','2.0')
from gi.repository import Rsvg
FIG = Path(__file__).resolve().parents[1]/'figures'
(FIG.parent/".build").mkdir(exist_ok=True)
for f in sorted(FIG.glob('*.svg')):
    if sys.argv[1:] and not any(f.name.startswith(n) for n in sys.argv[1:]): continue
    doc = Rsvg.Handle.new_from_file(str(f))
    viewport = Rsvg.Rectangle()
    viewport.x=viewport.y=0
    viewport.width,viewport.height = w,h = (doc.get_dimensions().width, doc.get_dimensions().height)
    for mode in ('pdf','png','preview'):
        if mode=='pdf':
            surface=cairo.PDFSurface(str(f.with_suffix('.pdf')),w/2,h/2)
            scale=.5
        else:
            scale=2.5 if mode=='png' else 1
            surface=cairo.ImageSurface(cairo.FORMAT_ARGB32,int(w*scale),int(h*scale))
        ctx=cairo.Context(surface)
        ctx.scale(scale,scale)
        assert doc.render_document(ctx,viewport)
        if mode!='pdf':
            dest=f.with_suffix('.png') if mode=='png' else FIG.parent/'.build'/(f.stem+'.png')
            surface.write_to_png(str(dest))
        surface.finish()
