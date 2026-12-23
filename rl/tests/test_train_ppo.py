"""El entrenador arranca como lo documenta el README, sin las rutas que añade pytest."""
import os
import subprocess
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
# Doble de stable-baselines3: la suite no instala torch.
PPO_FALSO = '''
import numpy as np
class PPO:
    def __init__(self, *a, **k): pass
    def learn(self, total_timesteps): print("ENTRENA", total_timesteps)
    def save(self, ruta): print("GUARDA", ruta)
    @classmethod
    def load(cls, ruta): print("CARGA", ruta); return cls()
    def predict(self, obs, deterministic): return np.array([0.0], dtype=np.float32), None
'''


def _correr(tmp_path, *args):
    (tmp_path / "stable_baselines3.py").write_text(PPO_FALSO)
    env = dict(os.environ, PYTHONPATH=str(tmp_path))
    return subprocess.run([sys.executable, "-m", "rl.train_ppo", "--episodes-eval", "1", *args],
                          cwd=RAIZ, env=env, capture_output=True, text=True)


def test_entrena_desde_la_raiz_del_repo(tmp_path):
    r = _correr(tmp_path, "--timesteps", "10")
    assert r.returncode == 0, r.stderr
    assert "ENTRENA 10" in r.stdout and "GUARDA" in r.stdout and "exito=" in r.stdout


def test_load_evalua_sin_volver_a_entrenar(tmp_path):
    r = _correr(tmp_path, "--load", "modelo")
    assert r.returncode == 0, r.stderr
    assert "CARGA modelo" in r.stdout and "exito=" in r.stdout
    assert "ENTRENA" not in r.stdout and "GUARDA" not in r.stdout
