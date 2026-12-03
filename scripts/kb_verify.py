"""Проверка полок базы трейдера на истории: python scripts/kb_verify.py <папка market/1h> [выход.md]"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradebot.kb import verify  # noqa: E402

if __name__ == "__main__":
    folder = Path(sys.argv[1])
    t = time.time()
    res = verify.run(folder)
    rows = verify.evaluate(res)
    btc = res["hist"]["BTC"]
    period = (time.strftime("%d.%m.%Y", time.gmtime(btc[res["range"][0]].t)) + "–"
              + time.strftime("%d.%m.%Y", time.gmtime(btc[res["range"][1]].t)))
    md = verify.markdown(rows, period)
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    if out:
        out.write_text(md)
        out.with_suffix(".json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    print(md)
    print(f"за {time.time() - t:.0f} с")
