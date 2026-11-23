"""Migração do banco SQLite: colunas da conferência do CNPJ da SEFAZ.

Adiciona em ``fornecedores_uf``:
    cnpj_sefaz          CNPJ oficial da SEFAZ da UF (só dígitos)
    cnpj_vinculado      CNPJ que o fornecedor vinculado tem no Winthor
    cnpj_situacao       resultado da última conferência
    cnpj_verificado_em  quando a última conferência rodou

A aplicação JÁ aplica esta migração sozinha ao subir (``create_app()`` chamado
por ``run.py``/``scripts/iniciar_sistema.py`` — ver
``app/services/migracoes_schema.py``). Este script existe para conferência
manual, no padrão dos demais ``scripts/migrar_*.py``:

    python scripts/migrar_cnpj_sefaz_fornecedor.py --check   # só confere
    python scripts/migrar_cnpj_sefaz_fornecedor.py           # aplica
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, inspect  # noqa: E402

from config.config import BASE_DIR, Config  # noqa: E402
from app.services.migracoes_schema import (  # noqa: E402
    COLUNAS_FORNECEDORES_UF,
    garantir_colunas,
)

DB_PATH = os.path.join(
    BASE_DIR,
    Config.config_data.get('database', {}).get('sqlite_path', 'data/gnre_integration.db'),
)


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    somente_check = '--check' in argv

    if not os.path.exists(DB_PATH):
        print(f"Banco não encontrado em {DB_PATH}. Nada a migrar.")
        return 0

    engine = create_engine(f"sqlite:///{DB_PATH}")
    inspetor = inspect(engine)
    if 'fornecedores_uf' not in inspetor.get_table_names():
        print("Tabela fornecedores_uf ainda não existe. Rode a aplicação uma vez.")
        return 0

    existentes = {c['name'] for c in inspetor.get_columns('fornecedores_uf')}
    faltando = [nome for nome in COLUNAS_FORNECEDORES_UF if nome not in existentes]

    if somente_check:
        if faltando:
            print("Faltam colunas em fornecedores_uf: " + ', '.join(faltando))
            return 1
        print("Schema de fornecedores_uf OK (colunas da conferência de CNPJ presentes).")
        return 0

    adicionadas = garantir_colunas(engine=engine)
    if adicionadas:
        print("Colunas adicionadas em fornecedores_uf: " + ', '.join(adicionadas))
    else:
        print("Nada a fazer: colunas da conferência de CNPJ já existem.")
    print("Migração concluída.")
    return 0


if __name__ == '__main__':
    sys.exit(main())
