"""Write the program out as `ouro export` does: ExportProgram.py <format> <file>.

The format is one of `ouro export`'s (c, ascii, html, json, sarif, ihex); both answers come
from the script's arguments, or from ExportProgram.properties.
"""

from pathlib import Path

from ouroboros.api.export import FORMATS, write
from ouroboros.api.script import running

script = running()
format = script.askChoice("Export", "format", list(FORMATS))
with Path(script.askString("Export", "file")).open("w", encoding="utf-8") as out:
    write(script.api.analysis, format, out, pipeline=script.api.pipeline)
