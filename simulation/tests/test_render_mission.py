"""El video en alta resolucion muestra la mision real, sin alterarla."""
import math

import numpy as np
import pytest

import record_mission
import render_mission as rm
import sim_mission


@pytest.fixture(scope="module")
def mision():
    return rm.grabar()


def test_graba_la_misma_mision_y_retira_el_envoltorio(mision):
    original = sim_mission.render
    ticks, resultado = rm.grabar()
    _, referencia = record_mission.grabar_mision()
    assert sim_mission.render is original
    assert resultado == referencia
    assert len(ticks) == resultado["ticks"]


def test_el_avance_reconstruido_coincide_con_la_franja_que_pinta_el_simulador(mision, monkeypatch):
    distancias, original = [], sim_mission.paint_stop_line

    def anotar(img, dist, *args, **kwargs):
        distancias.append(dist)
        return original(img, dist, *args, **kwargs)

    monkeypatch.setattr(sim_mission, "paint_stop_line", anotar)
    ticks, _ = rm.grabar()
    # Tras un giro el tick se dibuja ya en el tramo siguiente: ahi no hay franja que comparar.
    cerca = [rm.LARGO_TRAMO - t["s"] for t in ticks
             if 0 < rm.LARGO_TRAMO - t["s"] <= sim_mission.STOP_LINE_PAINT_M]
    assert len(cerca) > 20
    for dist in cerca:
        assert min(abs(dist - d) for d in distancias) < 1e-9


def test_la_pista_pinta_las_lineas_donde_las_ve_el_robot():
    """Amarilla y blanca caen en el mismo pixel que en la camara simulada."""
    e = rm.CAM_W / rm.IMG_W
    for off, dpsi, k in ((0.0, 0.0, 0.0), (0.03, 0.1, 1.2), (-0.02, -0.1, -1.2)):
        grande = rm.pista(0.0, off, dpsi, k)
        camara = sim_mission.render(off, dpsi, k)
        blancos = np.argwhere((camara == 240).all(axis=2))
        v, u = blancos[blancos[:, 0] > blancos[:, 0].max() - 14].mean(axis=0)   # la mas cercana
        assert grande[int(v * e), int(u * e)].min() > 180


def test_el_cuadro_tiene_el_tamano_y_estado_esperados(mision):
    ticks, resultado = mision
    frenado = next(i for i, t in enumerate(ticks) if t["estado"] == "STOPPED")
    img = rm.cuadro(ticks, frenado, 0.5, resultado["turns_taken"])
    assert img.shape == (rm.ALTO, rm.ANCHO, 3)
    assert tuple(img[200, rm.COL_X + 46]) == rm.ESTADOS["STOPPED"][1]
    assert {t["estado"] for t in ticks} <= set(rm.ESTADOS)


def test_el_trazado_gira_segun_la_ruta():
    tramos, final = rm.trazado(["right", "straight", "left"])
    giro = sum(rm._curvatura(i) for i in range(3)) * rm.LARGO_TRAMO
    assert len(tramos) == 3
    assert math.isclose(final[2], giro - math.pi / 2 + math.pi / 2, abs_tol=1e-9)
