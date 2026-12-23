#!/usr/bin/env python3
"""Comprueba de una vez las demos, el video y el notebook, sin robot.

Las demos narran su resultado y escriben FALLO si algo sale mal, pero terminan con
codigo 0. Aqui se exige codigo 0, que digan OK y que no aparezca FALLO.

Uso:  make verify        (sale con codigo 1 si algo falla)
"""
import ast
import json
import re
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
DEMOS = ("sim-auto", "sim-loop", "sim-mission", "tile-route")


def demo_correcta(codigo, salida):
    """True si la demo termino bien y ella misma informa OK."""
    return codigo == 0 and "FALLO" not in salida and re.search(r"\bOK\b", salida) is not None


def _make(*args):
    r = subprocess.run(["make", *args], cwd=RAIZ, capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def verificar_demo(objetivo):
    codigo, salida = _make(objetivo)
    return objetivo, demo_correcta(codigo, salida), salida


def verificar_video(carpeta):
    """Graba el video de nuevo y revisa que sea un GIF animado de una mision completa."""
    from PIL import Image

    gif = Path(carpeta) / "sim-mission.gif"
    codigo, salida = _make("sim-video", "GIF={}".format(gif))
    ok = codigo == 0 and "llego=True" in salida and gif.exists()
    if ok:
        with Image.open(gif) as img:
            ok = img.n_frames > 20
            salida += "{} frames, {}x{}".format(img.n_frames, *img.size)
    return "sim-video", ok, salida


def verificar_notebook():
    """El notebook de Colab es JSON valido y su Python compila."""
    ruta = RAIZ / "training" / "notebooks" / "colab_yolo26.ipynb"
    try:
        for celda in json.loads(ruta.read_text(encoding="utf-8"))["cells"]:
            if celda["cell_type"] == "code":
                ast.parse("".join(x for x in celda["source"] if not x.startswith(("!", "%"))))
    except (ValueError, KeyError, SyntaxError) as e:
        return "notebook", False, repr(e)
    return "notebook", True, ""


def main():
    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor() as pool:
        tareas = [pool.submit(verificar_demo, d) for d in DEMOS]
        tareas += [pool.submit(verificar_video, tmp), pool.submit(verificar_notebook)]
        resultados = [t.result() for t in tareas]
    for nombre, ok, salida in resultados:
        print("  [{}] {}".format("OK" if ok else "FALLA", nombre))
        if not ok:
            print(salida)
    return 0 if all(ok for _, ok, _ in resultados) else 1


if __name__ == "__main__":
    raise SystemExit(main())
