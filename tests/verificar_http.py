"""Checagens reais, com dois subprocessos em loopback (sem dependência de Pytest)."""
import importlib.util
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time

BASE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("validador_oficial", BASE / "validador/validar.py")
v = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v)


def boot(script, port, env, log):
    proc = subprocess.Popen([sys.executable, "-B", str(BASE / script)], cwd=BASE,
                            env=env, stdout=log, stderr=log)
    for _ in range(100):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return proc
        except OSError:
            if proc.poll() is not None:
                raise RuntimeError(f"Servidor {script} saiu com {proc.returncode}")
            time.sleep(.05)
    stop(proc)
    raise TimeoutError(f"{script} não abriu a porta {port}")


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def main():
    mport, aport = (int(os.getenv(name, default)) for name, default in (
        ("PONTE_TEST_MCP_PORT", 17301), ("PONTE_TEST_A2A_PORT", 17300)))
    mbase, abase = (f"http://127.0.0.1:{p}" for p in (mport, aport))
    murl, aurl = f"{mbase}/mcp", f"{abase}/a2a"
    env = dict(os.environ, MCP_PORT=str(mport), A2A_PORT=str(aport), MCP_URL=murl,
               A2A_PUBLIC_URL=aurl, REQUEST_STATE_SECRET=secrets.token_hex(32))
    with tempfile.TemporaryDirectory() as directory:
        log_path = Path(directory) / "mcp.log"
        with log_path.open("wb") as mlog, (Path(directory) / "a2a.log").open("wb") as alog:
            mcp = boot("servidor-mcp/main.py", mport, env, mlog)
            try:
                agent = boot("agente/main.py", aport, env, alog)
                try:
                    proc = subprocess.run([sys.executable, "-B", str(BASE / "validador/validar.py"),
                                           "--agente", abase, "--mcp", mbase],
                                          check=True, capture_output=True, text=True)
                    print(proc.stdout, end="")
                    trace = re.search(r"trace-id desta execucao: (\w+)", proc.stdout)[1]
                    lines = [ln for ln in log_path.read_text().splitlines()
                             if trace in ln and 'id="mcp-' in ln]
                    assert lines and 'method="tools/list"' in lines[0], lines
                    assert any('method="resources/read"' in ln for ln in lines), lines
                    assert any('method="tools/call"' in ln for ln in lines), lines
                    print("EXTRA: trace do validador chegou ao MCP; descoberta anterior à chamada.")
                    stop(mcp)
                    mcp = boot("servidor-mcp/main.py", mport, env, mlog)
                    # A task nova pausa no MCP. Reiniciar somente o processo MCP.
                    pedido = ("reservar sala=sala-garagem inicio=2026-11-03T14:00:00-03:00 "
                              "fim=2026-11-03T15:00:00-03:00 responsavel=Teste Reinicio")
                    trace_id = secrets.token_hex(16)
                    parent = f"00-{trace_id}-{secrets.token_hex(8)}-01"
                    task = v.tarefa_de(v.enviar(aurl, pedido, traceparent=parent))
                    assert task["status"]["state"] == "TASK_STATE_INPUT_REQUIRED", task
                    assert "sala-fusca, sala-mirante" in task["status"]["message"]["parts"][0]["text"]
                    old_pid = mcp.pid
                    stop(mcp)
                    mcp = boot("servidor-mcp/main.py", mport, env, mlog)
                    assert mcp.pid != old_pid
                    done = v.tarefa_de(v.enviar(aurl, "escolha=sala-mirante", task["id"]))
                    assert done["id"] == task["id"] and done["status"]["state"] == "TASK_STATE_COMPLETED", done
                    assert "sala-mirante" in done["artifacts"][0]["parts"][0]["text"]
                    repeat = v.enviar(aurl, "escolha=sala-mirante", task["id"])
                    assert "error" in repeat
                    calls = [ln for ln in log_path.read_text().splitlines()
                             if trace_id in ln and 'method="tools/call"' in ln]
                    ids = [re.search(r'id="([^"]+)"', ln)[1] for ln in calls]
                    assert len(ids) == 2 and len(set(ids)) == 2, calls
                    print("EXTRA: reinício real do MCP com Task pausada; mesma Task e trace, RPC id novo, repetição recusada.")
                finally:
                    stop(agent)
            except subprocess.CalledProcessError as exc:
                print(exc.stdout)
                print(exc.stderr, file=sys.stderr)
                raise
            finally:
                stop(mcp)


if __name__ == "__main__":
    main()
