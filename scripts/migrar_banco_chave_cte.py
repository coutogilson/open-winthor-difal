"""
Migração do banco SQLite: adiciona a coluna ``chave_cte`` na tabela
``notas_fiscais`` (se ainda não existir).

Conserva os dados existentes (notas já sincronizadas + guias em ERRO que
você deseja reenviar). Uso: python scripts/migrar_banco_chave_cte.py
"""
import sys
import os
import sqlite3

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.config import Config, BASE_DIR

DB_PATH = os.path.join(BASE_DIR, Config.config_data.get('database', {}).get('sqlite_path', 'data/gnre_integration.db'))

def main():
    if not os.path.exists(DB_PATH):
        print(f"Banco não encontrado em {DB_PATH}. Nada a migrar.")
        return

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    # Verifica se a coluna já existe
    cursor.execute("PRAGMA table_info(notas_fiscais)")
    colunas = [row[1] for row in cursor.fetchall()]
    if 'chave_cte' in colunas:
        print("Coluna chave_cte já existe. Nada a fazer.")
    else:
        cursor.execute("ALTER TABLE notas_fiscais ADD COLUMN chave_cte VARCHAR(44)")
        print("Coluna chave_cte adicionada com sucesso em notas_fiscais.")

    conn.commit()
    conn.close()
    print("Migração concluída.")

if __name__ == '__main__':
    main()