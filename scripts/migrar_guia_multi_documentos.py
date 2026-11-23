"""Migração: Guia Multi-Documentos (tipoGnre=1)

Adiciona suporte para guias que consolidam múltiplas notas (ex.: MA — valor
mínimo R$ 10,00 configurado em ``config/gnre_uf/100102/MA.json``).

Mudanças no SQLite (``data/gnre_integration.db`` — produção):
1. Adiciona coluna ``is_multi`` em ``guias_gnre`` (BOOLEAN, default 0)
2. Cria tabela ``guias_notas_vinculos`` (N:N entre guia e nota) + índices
3. Adiciona coluna ``nota_id`` em ``lancamentos_winthor`` (PCLANC individual
   por nota nas guias consolidadas — 25/08/2026)

O script é IDEMPOTENTE: pode ser executado quantas vezes for preciso (produção
e desenvolvimento) sem efeitos colaterais.

Uso:
    python scripts/migrar_guia_multi_documentos.py            # migra
    python scripts/migrar_guia_multi_documentos.py --check    # apenas verifica
"""
import os
import sys
import sqlite3

# Adiciona o diretório raiz ao path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.config import Config  # noqa: E402


def _resolver_db_path():
    """Resolve o caminho físico do SQLite a partir da URI do Config.

    Lida com ``sqlite:///caminho`` absoluto (Windows/macOS/Linux) e com
    caminho relativo à raiz do projeto (fallback de segurança).
    """
    uri = Config.SQLALCHEMY_DATABASE_URI or ''
    db_path = uri.replace('sqlite:///', '').replace('sqlite://', '')
    if not db_path:
        db_path = 'data/gnre_integration.db'
    if not os.path.isabs(db_path):
        db_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            db_path
        )
    return os.path.normpath(db_path)


def _estrutura_atual(conn):
    """Retorna o estado atual do banco (colunas + tabela vínculos)."""
    cur = conn.cursor()
    cur.execute('PRAGMA table_info(guias_gnre)')
    colunas = {col[1] for col in cur.fetchall()}
    cur.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='guias_notas_vinculos'"
    )
    tem_tabela = cur.fetchone() is not None
    cur.execute('PRAGMA table_info(lancamentos_winthor)')
    colunas_lanc = {col[1] for col in cur.fetchall()}
    return colunas, tem_tabela, colunas_lanc


def migrar():
    """Executa a migração do banco SQLite (idempotente)."""
    db_path = _resolver_db_path()

    if not os.path.exists(db_path):
        print(f"❌ Banco de dados não encontrado: {db_path}")
        print("   Verifique [database] sqlite_path em config/config.toml")
        return False

    print(f"[INFO] Banco alvo: {db_path}")
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()

    try:
        # 1. Adicionar coluna `is_multi` em `guias_gnre`
        cursor.execute("PRAGMA table_info(guias_gnre)")
        colunas = [col[1] for col in cursor.fetchall()]

        if 'is_multi' not in colunas:
            print("  [ADD] Adicionando coluna `is_multi` em `guias_gnre`...")
            cursor.execute("ALTER TABLE guias_gnre ADD COLUMN is_multi BOOLEAN DEFAULT 0")
            print("  [OK] Coluna `is_multi` adicionada (default 0 = guia simples)")
        else:
            print("  [INFO] Coluna `is_multi` ja existe")

        # 2. Criar tabela `guias_notas_vinculos`
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS guias_notas_vinculos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guia_id INTEGER NOT NULL,
                nota_id INTEGER NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (guia_id) REFERENCES guias_gnre(id),
                FOREIGN KEY (nota_id) REFERENCES notas_fiscais(id),
                UNIQUE(guia_id, nota_id)
            )
        """)
        print("  [OK] Tabela `guias_notas_vinculos` garantida (N:N guia <-> nota)")

        # 3. Criar índices
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS ix_guias_notas_vinculos_guia_id "
            "ON guias_notas_vinculos(guia_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS ix_guias_notas_vinculos_nota_id "
            "ON guias_notas_vinculos(nota_id)"
        )
        print("  [OK] Indices criados (guia_id, nota_id)")

        # 4. Adicionar coluna `nota_id` em `lancamentos_winthor`
        # (25/08/2026 — PCLANC INDIVIDUAL por nota na guia consolidada)
        cursor.execute("PRAGMA table_info(lancamentos_winthor)")
        colunas_lanc = {col[1] for col in cursor.fetchall()}
        if 'nota_id' not in colunas_lanc:
            print("  [ADD] Adicionando coluna `nota_id` em `lancamentos_winthor`...")
            cursor.execute(
                "ALTER TABLE lancamentos_winthor ADD COLUMN nota_id INTEGER"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS ix_lancamentos_winthor_nota_id "
                "ON lancamentos_winthor(nota_id)"
            )
            print("  [OK] Coluna `nota_id` adicionada (+ índice)")
        else:
            print("  [INFO] Coluna `lancamentos_winthor.nota_id` ja existe")

        conn.commit()

        # Relatório final
        colunas_final, tem_tabela_final, colunas_lanc_final = _estrutura_atual(conn)
        cursor.execute("SELECT COUNT(*) FROM guias_gnre")
        total_guias = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM guias_notas_vinculos")
        total_vinculos = cursor.fetchone()[0]

        print(f"\n[OK] Migracao concluida com sucesso!")
        print(f"     guias_gnre.is_multi               : {'OK' if 'is_multi' in colunas_final else 'FALTA'}")
        print(f"     guias_notas_vinculos (tabela)     : {'OK' if tem_tabela_final else 'FALTA'}")
        print(f"     lancamentos_winthor.nota_id       : {'OK' if 'nota_id' in colunas_lanc_final else 'FALTA'}")
        print(f"     Total de guias no banco           : {total_guias}")
        print(f"     Total de vinculos N:N             : {total_vinculos}")
        return True

    except Exception as e:
        conn.rollback()
        print(f"\n[ERRO] Erro na migracao: {e}")
        return False
    finally:
        conn.close()


def verificar():
    """Apenas verifica o estado da migração (sem alterar nada)."""
    db_path = _resolver_db_path()
    if not os.path.exists(db_path):
        print(f"❌ Banco de dados não encontrado: {db_path}")
        return False

    conn = sqlite3.connect(db_path)
    try:
        colunas, tem_tabela, colunas_lanc = _estrutura_atual(conn)
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM guias_gnre")
        total_guias = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM guias_notas_vinculos")
        total_vinculos = cur.fetchone()[0] if tem_tabela else 0

        print(f"[CHECK] Banco: {db_path}")
        print(f"        guias_gnre.is_multi           : {'OK' if 'is_multi' in colunas else 'FALTA'}")
        print(f"        guias_notas_vinculos (tabela) : {'OK' if tem_tabela else 'FALTA'}")
        print(f"        lancamentos_winthor.nota_id   : {'OK' if 'nota_id' in colunas_lanc else 'FALTA'}")
        print(f"        Total de guias                : {total_guias}")
        print(f"        Total de vinculos N:N         : {total_vinculos}")
        return ('is_multi' in colunas) and tem_tabela and ('nota_id' in colunas_lanc)
    finally:
        conn.close()


if __name__ == '__main__':
    if '--check' in sys.argv:
        sucesso = verificar()
    else:
        sucesso = migrar()
    sys.exit(0 if sucesso else 1)
