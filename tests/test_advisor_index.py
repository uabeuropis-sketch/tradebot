import csv
import time

from tradebot.crypto import advisor


def _row(did, verdict="одобрено"):
    r = {k: "" for k in advisor.DOSSIER_HEAD}
    r.update(decision_id=did, verdict=verdict, learn_verdict="за", situation_against="нет", scen_worst5_usd="-1.5",
             reasoning="строка\nс переносом")
    return [r[k] for k in advisor.DOSSIER_HEAD]


def test_dossier_index_reads_only_new_tail(tmp_path):
    """03.12: обвал закрыл сотни позиций арены, каждое закрытие читало весь dossiers.csv (100+ МБ) — цикл цен
    стоял 769 с. Индекс дочитывает только новые строки и находит решение по номеру."""
    p = tmp_path / "dossiers.csv"
    with p.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(advisor.DOSSIER_HEAD)
        for i in range(2000):
            w.writerow(_row(f"Р-{i}"))
    idx = advisor.dossier_index(tmp_path)
    assert idx["Р-1999"]["verdict"] == "одобрено" and idx["Р-5"]["worst5_usd"] == -1.5
    with p.open("a", newline="") as fh:
        csv.writer(fh).writerow(_row("Р-новое", "урезано"))
    assert advisor.dossier_index(tmp_path)["Р-новое"]["verdict"] == "урезано"
    t = time.time()
    for _ in range(500):                                   # 500 закрытий подряд — без перечитывания файла
        advisor.dossier_index(tmp_path).get("нет такого")
    assert time.time() - t < 0.5


def test_dossier_index_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(advisor, "INDEX_KEEP", 100)
    p = tmp_path / "dossiers.csv"
    with p.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(advisor.DOSSIER_HEAD)
        for i in range(300):
            w.writerow(_row(f"Р-{i}"))
    idx = advisor.dossier_index(tmp_path)
    assert len(idx) == 100 and "Р-299" in idx and "Р-0" not in idx
