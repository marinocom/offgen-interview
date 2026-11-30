"""slidefix: detect and repair text overlaps on PowerPoint slides.

Pipeline:  parse (.pptx -> Slide model)  ->  textlayout (estimate where text really lands)
           ->  detect (issues with severity)  ->  agent (propose -> simulate -> verify -> apply)
           ->  writer (model -> .pptx)        ->  render (PNG for humans)
"""
__version__ = "0.1.0"
