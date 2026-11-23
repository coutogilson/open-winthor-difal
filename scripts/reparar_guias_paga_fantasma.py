"""
Corrige guias PAGA fantasma (bug de propagação do status PAGA).

PROBLEMA (08/09/2026): em `lancamento_winthor.py`, a propagação do status PAGA
usava `GuiaGNRE.status != 'PAGA'`, o que marcava como PAGA TODAS as guias
da nota quando se detectava o pagamento no PCLANC — INCLUÍDAS guias
CANCELADAS/ERRO históricas de cancelamentos/reintegrações. Isso inflaba
a contabilidade (ex.: 127 guias PAGA para 119 notas pagadas).

IDENTIFICAÇÃO PRECISA: uma guia legitimamente PAGA NÃO tem
`motivo_cancelamento` preenchido. As 8 guias fantasma neste banco têm
`status='PAGA'` E `motivo_cancelamento IS NOT NULL` (e `codigo_barras IS NULL`,
consistente com guias canceladas revertidas erroneamente a PAGA).

Este script reverte essas guias ao seu estado real CANCELADA e limpa
`data_pagamento`. Antes de escrever, faz um backup do banco em data/backups/.

Uso:
  python scripts/reparar_guias_paga_fantasma.py --check   # só lista, não escribe
  python scripts/reparar_guias_paga_fantasma.py           # aplica (con backup)
"""
import sys
import os
import shutil
import sqlite3
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.config import Config, BASE_DIR

DB_PATH = os.path.join(BASE_DIR, Config.config_data.get('database', {}).get('sqlite_path', 'data/gnre_integration.db'))
BACKUP_DIR = os.path.join(BASE_DIR, 'data', 'backups')

SQL_FANTASMAS = (
    "SELECT id, nota_id, codigo_barras, motivo_cancelamento, data_pagamento "
    "FROM guias_gnre "
    "WHERE status='PAGA' AND motivo_cancelamento IS NOT NULL"
)
SQL_REVERT = (
    "UPDATE guias_gnre SET status='CANCELADA', data_pagamento=NULL "
    "WHERE id = ?"
)


def main():
    check_only = '--check' in sys.argv

    if not os.path.exists(DB_PATH):
        print(f"Banco não encontrado em {DB_PATH}. Nada a fazer.")
        return

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    filas = cur.execute(SQL_FANTASMAS).fetchall()

    if not filas:
        print("Não há guias PAGA fantasma (status PAGA com motivo_cancelamento). Nada a fazer.")
        conn.close()
        return

    print(f"Encontradas {len(filas)} guias PAGA fantasma:\n")
    for r in filas:
        print(f"  guia_id={r['id']} | nota_id={r['nota_id']} | "
              f"codigo_barras={r['codigo_barras']} | data_pagamento={r['data_pagamento']} | "
              f"motivo={r['motivo_cancelamento']!r}")

    if check_only:
        print("\n[--check] Nada foi escrito. Executa sem --check para aplicar.")
        conn.close()
        return

    # Backup antes de escribir
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    backup_path = os.path.join(BACKUP_DIR, f'gnre_backup_pre_fix_paga_fantasma_{stamp}.db')
    shutil.copy2(DB_PATH, backup_path)
    print(f"\nBackup creado: {backup_path}")

    ids = [r['id'] for r in filas]
    cur.executemany(SQL_REVERT, [(i,) for i in ids])
    conn.commit()

    n_apag = cur.execute("SELECT COUNT(*) FROM guias_gnre WHERE status='PAGA'").fetchone()[0]
    conn.close()

    print(f"\n{len(ids)} guias revertidas a CANCELADA (data_pagamento limpa).")
    print(f"Guias PAGA restantes (legítimas): {n_apag}.")
    print("O dashboard agora conta NOTAS distintas, coerentes com /notas.")


if __name__ == '__main__':
    main()