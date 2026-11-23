"""Migrações idempotentes de schema aplicadas na subida da aplicação.

O projeto não usa Alembic: ``db.create_all()`` cria tabelas novas, mas NÃO
adiciona coluna em tabela que já existe. Como o deploy preserva o
``data/gnre_integration.db`` do servidor (o SQLite é do servidor, não do
repositório), uma coluna nova no modelo sem esta migração derrubaria a
aplicação no primeiro deploy.

Por isso as colunas novas são garantidas aqui, de forma idempotente, ANTES do
seed (que já consulta ``FornecedorUF``). É o mesmo trabalho dos scripts
``scripts/migrar_*.py``, chamado automaticamente — o script equivalente existe
para conferência manual (``scripts/migrar_cnpj_sefaz_fornecedor.py --check``).
"""
from sqlalchemy import inspect, text

from app import db

# Colunas da conferência do CNPJ da SEFAZ (23/11/2026).
COLUNAS_FORNECEDORES_UF = {
    'cnpj_sefaz': 'VARCHAR(14)',
    'cnpj_vinculado': 'VARCHAR(14)',
    'cnpj_situacao': 'VARCHAR(20)',
    'cnpj_verificado_em': 'DATETIME',
    # Fornecedor que tem o CNPJ da SEFAZ no ERP (achado único) — "Usar este".
    'cnpj_codfornec_winthor': 'INTEGER',
    'cnpj_fornecedor_winthor': 'VARCHAR(200)',
}

# Colunas novas de guias_gnre.
# exige_emissao_manual (02/12/2026, NF 4029/PE — erro 326): rejeição
# definitiva da UF que só se resolve emitindo a GNRE Simples no portal.
COLUNAS_GUIAS_GNRE = {
    'exige_emissao_manual': 'BOOLEAN DEFAULT 0 NOT NULL',
}


def garantir_colunas(
    tabela: str = 'fornecedores_uf',
    colunas: dict | None = None,
    engine=None,
) -> list[str]:
    """Adiciona as colunas que faltam na tabela (``ALTER TABLE ADD COLUMN``).

    Args:
        tabela: nome da tabela (só nomes internos do projeto — nunca de
            entrada do usuário, por isso a interpolação no SQL).
        colunas: ``{nome: tipo SQL}``; sem argumento, usa as da conferência.
        engine: engine do SQLAlchemy. Padrão: a da aplicação (exige contexto).

    Returns:
        Lista das colunas criadas nesta chamada (vazia = já estava tudo lá,
        ou a tabela ainda não existe).
    """
    colunas = colunas or COLUNAS_FORNECEDORES_UF
    engine = engine or db.engine

    inspetor = inspect(engine)
    if tabela not in inspetor.get_table_names():
        return []

    existentes = {coluna['name'] for coluna in inspetor.get_columns(tabela)}
    adicionadas = []
    with engine.begin() as conexao:
        for nome, tipo in colunas.items():
            if nome in existentes:
                continue
            conexao.execute(text(f'ALTER TABLE {tabela} ADD COLUMN {nome} {tipo}'))
            adicionadas.append(nome)
    return adicionadas


def aplicar_migracoes() -> list[str]:
    """Aplica todas as migrações de schema conhecidas (idempotente)."""
    adicionadas = garantir_colunas()
    adicionadas += garantir_colunas('guias_gnre', COLUNAS_GUIAS_GNRE)
    return adicionadas
