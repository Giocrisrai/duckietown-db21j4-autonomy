"""Renderiza la mision simulada en un video de 2560x1440 a 60 cuadros por segundo.

La mision es la de `record_mission`: el cerebro decide solo con la camara sintetica
de 640x480, que se muestra en el video tal cual la recibe. La vista grande es otra
imagen del mismo instante, dibujada desde la pose simulada con la misma homografia:
el cerebro nunca la ve. Entre dos ticks (20 Hz) la pose se interpola.

    make sim-render                       # escribe docs/media/sim-mission.mp4
    python -m render_mission salida.mp4   # (con PYTHONPATH de las demos)

Requiere ffmpeg y Pillow >= 10.1 ademas de las dependencias de desarrollo.
"""
import math
import multiprocessing
import os
import subprocess
import sys
import tempfile
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

import record_mission
import sim_mission
from object_detection.lane_pose import HALF_LANE
from sim_closed_loop import IMG_W, _H

ANCHO, ALTO, FPS, DT = 2560, 1440, 60, 0.05
SUBCUADROS = round(FPS * DT)
LARGO_TRAMO = 1.0                       # m, el valor por defecto de la mision
CAM_X, CAM_Y, CAM_W, CAM_H = 60, 150, 1640, 1230
COL_X, COL_W = 1760, 740                # columna de la derecha

# Colores RGB
FONDO, PANEL, TEXTO, TENUE = (11, 18, 32), (20, 29, 46), (241, 245, 249), (148, 163, 184)
ESTADOS = {
    "LANE_FOLLOWING": ("Following the lane", (52, 211, 153)),
    "APPROACHING_INTERSECTION": ("Approaching the stop line", (251, 191, 36)),
    "AT_INTERSECTION": ("At the intersection", (96, 165, 250)),
    "STOPPED": ("Stopped", (248, 113, 113)),
    "TURNING": ("Turning", (96, 165, 250)),
}


def _curvatura(tramo):
    return sim_mission.SEG_CURVATURES[tramo % len(sim_mission.SEG_CURVATURES)]


def grabar():
    """Corre la mision y devuelve (ticks, resultado); cada tick trae pose, camara y orden."""
    poses, original = [], sim_mission.render

    def render_grabado(off, dpsi, curvature=0.0):
        poses.append((float(off), float(dpsi), float(curvature)))
        return original(off, dpsi, curvature)

    sim_mission.render = render_grabado
    try:
        frames, resultado = record_mission.grabar_mision()
    finally:
        sim_mission.render = original

    ticks, s, tramo, previo = [], 0.0, 0, None
    for (off, dpsi, k), (imagen, orden, detecciones) in zip(poses, frames):
        estado, k_tick = orden["state"], k
        if previo == "TURNING" and estado == "LANE_FOLLOWING":   # empieza el tramo siguiente
            tramo, s, off, dpsi = tramo + 1, 0.0, 0.03, 0.0
            k = _curvatura(tramo)
        ticks.append({"s": s, "off": off, "dpsi": dpsi, "k": k, "tramo": tramo, "imagen": imagen,
                      "estado": estado, "v": float(orden["v"]), "omega": float(orden["omega"]),
                      "giro": orden.get("turn"), "detecciones": detecciones})
        if estado in ("LANE_FOLLOWING", "APPROACHING_INTERSECTION"):
            s += orden["v"] * math.cos(dpsi) / max(1.0 - off * k_tick, 1e-3) * DT
        previo = estado
    return ticks, resultado


# ---------------------------------------------------------------- vista de la pista

@lru_cache(maxsize=1)
def _suelo():
    """Punto de suelo (x, y) en metros y tamano de cada pixel, para la vista grande."""
    escala = CAM_W / IMG_W
    u, v = np.meshgrid((np.arange(CAM_W) + .5) / escala, (np.arange(CAM_H) + .5) / escala)
    p = np.stack([u, v, np.ones_like(u)], axis=-1) @ np.asarray(_H, float).T
    x, y = p[..., 0] / p[..., 2], p[..., 1] / p[..., 2]
    # Sobre el horizonte la proyeccion cambia de signo: esos pixeles son cielo.
    cielo = ~((x > 0) & (np.gradient(x, axis=0) < 0))
    x, y = np.where(cielo, 50.0, x), np.where(cielo, 0.0, y)
    px, py = np.abs(np.gradient(x, axis=0)), np.abs(np.gradient(y, axis=1))
    px, py = np.where(cielo, 1.0, px), np.where(cielo, 1.0, py)
    return tuple(a.astype(np.float32) for a in (x, y, px, py)) + (cielo,)


@lru_cache(maxsize=1)
def _textura():
    """Ruido suave y repetible: da referencia visual de movimiento al suelo."""
    ruido = np.random.default_rng(7).normal(0, 1, (512, 512)).astype(np.float32)
    ancho = np.pad(ruido, 32, mode="wrap")              # para que los bordes empalmen
    capas = sum(cv2.GaussianBlur(ancho, (0, 0), g)[32:-32, 32:-32] * g for g in (1.0, 2.5, 7.0))
    return capas / capas.std()


def _banda(valor, centro, medio, pixel):
    """Cobertura 0..1 de una franja, con el borde suavizado al tamano del pixel."""
    return np.clip((medio - np.abs(valor - centro)) / np.maximum(pixel, 1e-4) + .5, 0, 1)


def pista(s, off, dpsi, k):
    """Dibuja la pista (RGB) vista desde la pose (s, off, dpsi) de un tramo de curvatura k."""
    x, y, px, py, cielo = _suelo()
    lx = math.cos(dpsi) * x - math.sin(dpsi) * y
    ly = off + math.sin(dpsi) * x + math.cos(dpsi) * y
    if abs(k) < 1e-9:
        largo, lado = lx, ly
    else:
        largo = np.arctan2(k * lx, 1 - k * ly) / k
        lado = (1 - np.hypot(k * lx, 1 - k * ly)) / k
    largo = largo + s
    pl = px + py * abs(math.sin(dpsi))

    detalle = cv2.remap(_textura(), (largo * 400 % 512).astype(np.float32),
                        (lado * 400 % 512).astype(np.float32), cv2.INTER_LINEAR,
                        borderMode=cv2.BORDER_WRAP) * np.clip(1 - px * 120, 0, 1)
    img = np.empty((*x.shape, 3), np.float32)
    img[:] = (58, 104, 74)
    img += (detalle * 5)[..., None]

    def pintar(color, cobertura):
        img[:] = img + (np.asarray(color, np.float32) - img) * cobertura[..., None]

    en_tramo = np.clip((LARGO_TRAMO - largo) / np.maximum(pl, 1e-4) + .5, 0, 1)
    cruce = _banda(largo, LARGO_TRAMO + .33, .33, pl)
    asfalto = np.maximum(_banda(lado, HALF_LANE, 2 * HALF_LANE + .05, py) * en_tramo, cruce)
    pintar((52, 56, 64), asfalto)
    img += (detalle * asfalto * 1.5)[..., None]
    tramos = _banda(np.mod(largo, .10), .05, .032, pl)
    pintar((238, 238, 234), _banda(lado, -HALF_LANE, .012, py) * en_tramo)
    pintar((238, 238, 234), _banda(lado, 3 * HALF_LANE, .012, py) * en_tramo)
    pintar((246, 196, 40), _banda(lado, HALF_LANE, .009, py) * en_tramo * tramos)
    pintar((214, 48, 49), _banda(largo, LARGO_TRAMO, .014, pl) * _banda(lado, 0, HALF_LANE - .012, py))

    bruma = np.clip((x - .8) / 3.0, 0, 1)
    pintar((122, 151, 178), bruma)
    altura = np.linspace(0, 1, CAM_H, dtype=np.float32)[:, None] * CAM_H / (.29 * CAM_H)
    degradado = np.stack([np.broadcast_to(a + (b - a) * np.clip(altura, 0, 1), x.shape)
                          for a, b in ((34, 122), (58, 151), (94, 178))], axis=-1)
    img[cielo] = degradado[cielo]
    return np.clip(img, 0, 255).astype(np.uint8)


def _pato(img, det, opacidad):
    """Dibuja el pato y su caja donde el simulador informa la deteccion."""
    e = CAM_W / IMG_W
    x1, y1, x2, y2 = (v * e for v in det["bbox"])
    w, h, cx = x2 - x1, y2 - y1, (x1 + x2) / 2
    capa = img.copy()

    def elipse(x, y, a, b, color, giro=0):
        cv2.ellipse(capa, (round(x * 16), round(y * 16)), (round(a * 16), round(b * 16)), giro,
                    0, 360, color, -1, cv2.LINE_AA, 4)

    elipse(cx, y2 - h * .03, w * .50, h * .06, (32, 35, 41))
    elipse(cx, y2 - h * .27, w * .46, h * .24, (226, 160, 22))
    elipse(cx, y2 - h * .30, w * .44, h * .23, (250, 200, 40))
    for lado in (-1, 1):
        elipse(cx + lado * w * .33, y2 - h * .30, w * .12, h * .15, (236, 174, 28), lado * -14)
    elipse(cx, y1 + h * .29, w * .31, h * .18, (238, 180, 30))
    elipse(cx, y1 + h * .275, w * .30, h * .17, (253, 210, 56))
    elipse(cx, y1 + h * .36, w * .15, h * .042, (222, 98, 20))
    elipse(cx, y1 + h * .345, w * .15, h * .034, (246, 128, 32))
    for lado in (-1, 1):
        elipse(cx + lado * w * .13, y1 + h * .24, w * .045, h * .030, (24, 24, 28))
        elipse(cx + lado * w * .13 + w * .012, y1 + h * .232, w * .015, h * .010, (255, 255, 255))
    cv2.rectangle(capa, (round(x1), round(y1)), (round(x2), round(y2)), (125, 211, 252), 4, cv2.LINE_AA)
    return cv2.addWeighted(capa, opacidad, img, 1 - opacidad, 0)


# ---------------------------------------------------------------- tablero

@lru_cache(maxsize=None)
def _fuente(tamano):
    from PIL import ImageFont
    return ImageFont.load_default(tamano)


GIROS = {"right": -math.pi / 2, "left": math.pi / 2, "straight": 0.0}


def _avanzar(x, y, a, k, s):
    """Pose tras recorrer s metros por un arco de curvatura k."""
    if abs(k) < 1e-9:
        return x + s * math.cos(a), y + s * math.sin(a), a
    b = a + k * s
    return x + (math.sin(b) - math.sin(a)) / k, y - (math.cos(b) - math.cos(a)) / k, b


def trazado(giros):
    """Pose inicial y curvatura de cada tramo en el plano, y la pose final."""
    x, y, a, tramos = 0.0, 0.0, 0.0, []
    for i, giro in enumerate(giros):
        k = _curvatura(i)
        tramos.append((x, y, a, k))
        x, y, a = _avanzar(x, y, a, k, LARGO_TRAMO)
        x, y, a = _avanzar(x, y, a, GIROS[giro] / .5, .5)
    return tramos, (x, y, a)


def _mapa(d, caja, tick, giros):
    x0, y0, x1, y1 = caja
    tramos, final = trazado(giros)
    lineas = [[_avanzar(*t[:3], t[3], u)[:2] for u in np.linspace(0, LARGO_TRAMO, 40)] for t in tramos]
    for i, giro in enumerate(giros):
        fin = _avanzar(*tramos[i][:3], tramos[i][3], LARGO_TRAMO)
        lineas[i] += [_avanzar(*fin, GIROS[giro] / .5, u)[:2] for u in np.linspace(0, .5, 20)]
    todos = np.array([p for linea in lineas for p in linea])
    ang = math.atan2(*(todos[-1] - todos[0])[::-1])     # la ruta se dibuja a lo ancho
    rot = np.array([[math.cos(ang), -math.sin(ang)], [math.sin(ang), math.cos(ang)]])
    todos = todos @ rot
    minimo, maximo = todos.min(0), todos.max(0)
    escala = min((x1 - x0 - 110) / (maximo - minimo)[0], (y1 - y0 - 110) / (maximo - minimo)[1])
    medio = (minimo + maximo) / 2

    def px(p):
        p = np.asarray(p) @ rot
        return ((x0 + x1) / 2 + (p[0] - medio[0]) * escala, (y0 + y1) / 2 - (p[1] - medio[1]) * escala)

    for linea in lineas:
        d.line([px(p) for p in linea], fill=(51, 65, 85), width=20, joint="curve")
    i = min(tick["tramo"], len(tramos) - 1)
    hecho = tick["s"] if tick["tramo"] < len(tramos) else LARGO_TRAMO + .5
    avance = [p for linea in lineas[:i] for p in linea]
    avance += [_avanzar(*tramos[i][:3], tramos[i][3], u)[:2]
               for u in np.linspace(0, min(hecho, LARGO_TRAMO), 40)]
    if tick["estado"] == "TURNING" or tick["tramo"] >= len(tramos):
        avance += lineas[i][40:40 + max(1, round(20 * tick["giro_hecho"]))]
    d.line([px(p) for p in avance], fill=(56, 189, 248), width=8, joint="curve")
    nodos = [_avanzar(*t[:3], t[3], LARGO_TRAMO)[:2] for t in tramos] + [final[:2]]
    for nombre, nodo in zip("ABCD", nodos):
        u, v = px(nodo)
        d.ellipse((u - 21, v - 21, u + 21, v + 21), fill=PANEL, outline=TENUE, width=3)
        d.text((u, v), nombre, font=_fuente(25), fill=TEXTO, anchor="mm")
    u, v = px(avance[-1])
    d.ellipse((u - 13, v - 13, u + 13, v + 13), fill=(253, 210, 56), outline=FONDO, width=3)


def _grafico(d, caja, serie, limite, color, titulo, valor):
    x0, y0, x1, y1 = caja
    d.text((x0, y0), titulo, font=_fuente(25), fill=TENUE)
    d.text((x1, y0), valor, font=_fuente(29), fill=TEXTO, anchor="ra")
    arriba, abajo = y0 + 48, y1
    bajo, alto = limite
    cero = abajo - (0 - bajo) / (alto - bajo) * (abajo - arriba)
    d.line((x0, cero, x1, cero), fill=(51, 65, 85), width=2)
    n = 120                                             # ultimos 6 s
    ultimos = serie[-n:]
    puntos = [(x1 - (len(ultimos) - 1 - i) * (x1 - x0) / (n - 1),
               abajo - (min(max(v, bajo), alto) - bajo) / (alto - bajo) * (abajo - arriba))
              for i, v in enumerate(ultimos)]
    if len(puntos) > 1:
        d.line(puntos, fill=color, width=5, joint="curve")


def _interpolar(ticks, i, f):
    """Estado del tick i con la pose avanzada una fraccion f hacia el siguiente."""
    t = dict(ticks[i])
    if i + 1 < len(ticks) and ticks[i + 1]["tramo"] == t["tramo"]:
        for c in ("s", "off", "dpsi"):
            t[c] += (ticks[i + 1][c] - t[c]) * f
    n = 0
    while i - n - 1 >= 0 and t["estado"] == "TURNING" and ticks[i - n - 1]["estado"] == "TURNING":
        n += 1
    m = n + 1
    while i + m - n < len(ticks) and ticks[i + m - n]["estado"] == "TURNING":
        m += 1
    t["giro_hecho"] = (n + f) / m if t["estado"] == "TURNING" else 1.0
    return t


def cuadro(ticks, i, f, giros):
    """Compone el cuadro (RGB) del instante i + f ticks."""
    from PIL import Image, ImageDraw

    t = _interpolar(ticks, i, f)
    escena = pista(t["s"], t["off"], t["dpsi"], t["k"])
    if t["estado"] == "TURNING":                        # el simulador resume el giro en 3 ticks
        siguiente = pista(0.0, 0.03, 0.0, _curvatura(t["tramo"] + 1))
        escena = cv2.addWeighted(siguiente, t["giro_hecho"], escena,
                                 1 - t["giro_hecho"], 0)
    for det in t["detecciones"]:
        nuevo = i == 0 or not ticks[i - 1]["detecciones"]
        escena = _pato(escena, det, (f + 1 / SUBCUADROS) if nuevo else 1.0)

    lienzo = Image.new("RGB", (ANCHO, ALTO), FONDO)
    d = ImageDraw.Draw(lienzo)
    d.text((CAM_X, 82), "Duckietown DB21-J4: autonomous mission", font=_fuente(52), fill=TEXTO, anchor="lm")
    d.text((COL_X + COL_W, 82), "Simulation  {:4.1f} s".format((i + f) * DT), font=_fuente(32),
           fill=TENUE, anchor="rm")
    mascara = Image.new("L", (CAM_W, CAM_H), 0)
    ImageDraw.Draw(mascara).rounded_rectangle((0, 0, CAM_W - 1, CAM_H - 1), 22, fill=255)
    lienzo.paste(Image.fromarray(escena), (CAM_X, CAM_Y), mascara)
    for det in t["detecciones"]:
        e = CAM_W / IMG_W
        d.text((CAM_X + det["bbox"][0] * e, CAM_Y + det["bbox"][1] * e - 14),
               "{} {:.2f}".format(det["class_name"], det["confidence"]), font=_fuente(34),
               fill=(186, 230, 253), anchor="lb")

    titulo, color = ESTADOS[t["estado"]]
    if t["estado"] == "STOPPED":
        titulo = "Braking: obstacle ahead" if t["detecciones"] else "Stopped at the line"
    elif t["estado"] == "TURNING":
        titulo = "Going straight" if t["giro"] == "straight" else "Turning {}".format(t["giro"])
    if i == len(ticks) - 1:
        titulo = "Destination reached"
    d.rounded_rectangle((COL_X, 150, COL_X + COL_W, 250), 18, fill=PANEL)
    d.ellipse((COL_X + 30, 184, COL_X + 62, 216), fill=color)
    d.text((COL_X + 86, 200), titulo, font=_fuente(42), fill=TEXTO, anchor="lm")

    izq, der = COL_X + 30, COL_X + COL_W - 30
    d.rounded_rectangle((COL_X, 270, COL_X + COL_W, 610), 18, fill=PANEL)
    _grafico(d, (izq, 290, der, 430), [x["v"] for x in ticks[:i + 1]], (0, .32), (52, 211, 153),
             "Speed", "{:.2f} m/s".format(t["v"]))
    _grafico(d, (izq, 452, der, 594), [x["omega"] for x in ticks[:i + 1]], (-1, 1), (96, 165, 250),
             "Turn rate", "{:+.2f} rad/s".format(t["omega"]))

    d.rounded_rectangle((COL_X, 630, COL_X + COL_W, 950), 18, fill=PANEL)
    d.text((izq, 650), "Route", font=_fuente(25), fill=TENUE)
    _mapa(d, (COL_X, 630, COL_X + COL_W, 950), t, giros)

    d.rounded_rectangle((COL_X, 970, COL_X + COL_W, 1380), 18, fill=PANEL)
    camara = cv2.resize(t["imagen"][..., ::-1], (460, 345), interpolation=cv2.INTER_AREA)
    lienzo.paste(Image.fromarray(camara), (izq, 1002))
    d.multiline_text((izq + 484, 1002), "What the\nrobot gets:\nthis 640x480\nimage, plus\nobstacle and\ndistance\nreadings",
                     font=_fuente(29), fill=TENUE, spacing=12)
    return np.asarray(lienzo)


def _parte(args):
    ticks, giros, carpeta, trabajador, trabajadores = args
    cv2.setNumThreads(1)
    for n in range(trabajador, len(ticks) * SUBCUADROS, trabajadores):
        i, resto = divmod(n, SUBCUADROS)
        cv2.imwrite(f"{carpeta}/{n:05d}.jpg", cuadro(ticks, i, resto / SUBCUADROS, giros)[..., ::-1],
                    [cv2.IMWRITE_JPEG_QUALITY, 95])


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    salida = Path(argv[0] if argv else "docs/media/sim-mission.mp4")
    salida.parent.mkdir(parents=True, exist_ok=True)
    ticks, resultado = grabar()
    if not resultado["reached"]:
        print("la mision no llego a destino: no se genera el video")
        return 1
    n = min(4, os.cpu_count() or 1)
    with tempfile.TemporaryDirectory() as carpeta:
        with multiprocessing.get_context("spawn").Pool(n) as grupo:
            grupo.map(_parte, [(ticks, resultado["turns_taken"], carpeta, w, n) for w in range(n)])
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-framerate", str(FPS), "-i", f"{carpeta}/%05d.jpg",
             "-vf", "tpad=stop_mode=clone:stop_duration=1.5", "-c:v", "libx264", "-preset", "slow",
             "-crf", "20", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(salida)], check=True)
    print("mision: llego={} giros={} paradas={}".format(
        resultado["reached"], resultado["turns_taken"], resultado["n_stops"]))
    print("video: {} ({}x{}, {} fps)".format(salida, ANCHO, ALTO, FPS))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
