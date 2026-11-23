"""Registry central de queries SQL usadas pelo sistema.

Todas as consultas ao Oracle Winthor (e SQLite) ficam centralizadas aqui,
com metadados para exibição na interface (botões info) e validação de
bind variables.

Regras:
- NUNCA incluir credenciais/senhas nos SQL.
- Usar bind variables (``:nome``) em todo SQL contra o Oracle.
- Queries de escrita (INSERT/UPDATE/DELETE) são identificadas com
  ``permissao='ESCRITA'`` e NUNCA devem ser executadas sem autorização.
"""

from app.services.queries_sync_notas import QUERY_SYNC_NOTAS


# ---------------------------------------------------------------------------
# Query: verificação de cancelamentos no Winthor
# ---------------------------------------------------------------------------
# ATENÇÃO (17/08/2026): a versão anterior fazia sub-consulta na tabela
# SQLite ``notas_fiscais`` dentro de SQL executado no Oracle (ORA-00942 —
# a verificação NUNCA funcionou). Corrigida para receber os NUMTRANSVENDA
# das notas ativas como BIND VARIABLES (placeholder {numtransvenda}
# substituído por :ntv_0, :ntv_1, ... — mesmo padrão de filiais em
# sync_notas). NUMTRANSVENDA é chave única da PCNFSAID (NUMNOTA repete).
# CORREÇÃO (09/12/2026): o chamador fatia os binds em lotes de 900 —
# lista IN com mais de 1.000 expressões é ORA-01795 no Oracle e matou a
# verificação em 10/11/2026 (NF 4178/BA). Ver winthor_sync.
QUERY_VERIFICAR_CANCELAMENTOS = """
SELECT p.NUMNOTA
      ,p.NUMTRANSVENDA
      ,p.CODFILIAL
      ,p.DTCANCEL
      ,p.OBS
FROM PCNFSAID p
WHERE p.DTCANCEL IS NOT NULL
  AND p.DTCANCEL >= :data_limite
  AND p.NUMTRANSVENDA IN ({numtransvenda})
"""


# ---------------------------------------------------------------------------
# Query: busca simplificada de notas por período
# ---------------------------------------------------------------------------
QUERY_NOTAS_PERIODO = """
SELECT
    p.CODFILIAL,
    p.NUMNOTA,
    NVL(p.DTSAIDAnf, p.dtsaida) DATA_SAIDA,
    p.CLIENTE,
    p.CGC CNPJ,
    p.UF,
    p.VLTOTAL
FROM PCNFSAID p
WHERE p.DTSAIDA BETWEEN :data_inicial AND :data_final
    AND p.DTCANCEL IS NULL
    AND p.ESPECIE = 'NF'
ORDER BY p.DTSAIDA DESC
"""


# ---------------------------------------------------------------------------
# Query: autenticação de usuário na tabela PCEMPR
# ---------------------------------------------------------------------------
QUERY_AUTENTICAR_PCEMPR = """
SELECT
    CASE
        WHEN SENHABD IS NOT NULL AND USUARIOBD IS NOT NULL
        THEN DECRYPT(SENHABD, USUARIOBD)
        ELSE NULL
    END AS SENHA_DEC,
    rowid,
    PCEMPR.USUARIOBD,
    MATRICULA,
    NOME
FROM PCEMPR
WHERE UPPER(PCEMPR.USUARIOBD) = UPPER(:usuariodb)
AND SENHABD IS NOT NULL
AND DECRYPT(SENHABD, USUARIOBD) <> 'PADRAO'
AND DT_EXCLUSAO IS NULL
AND DTDEMISSAO IS NULL
"""


# ---------------------------------------------------------------------------
# Query: listagem de filiais ativas (pcfilial)
# ---------------------------------------------------------------------------
# Complemento solicitado pelo usuário (dados do emitente/filial para o XML GNRE):
#   SELECT CODIGO, RAZAOSOCIAL, CGC, ENDERECO ||', ' || NUMERO2 AS ENDERECO,
#          UF, CIDADE, CODMUN AS CODMUNICIPIO
#   FROM pcfilial
#   WHERE DTEXCLUSAO IS NULL and codigo <> 99
#   ORDER BY codigo
# O campo CODMUN (7 dígitos IBGE) é usado para montar o <municipio> do
# contribuinteEmitente (5 últimos dígitos, conforme TCodMunIBGE).
QUERY_LISTAR_FILIAIS = """
SELECT CODIGO
      ,RAZAOSOCIAL
      ,CGC
      ,ENDERECO || ', ' || NVL(NUMERO, '') AS ENDERECO
      ,UF
      ,CIDADE
      ,SUBSTR(TO_CHAR(CODMUN), -5) AS CODMUNICIPIO
      ,CEP
FROM pcfilial
WHERE DTEXCLUSAO IS NULL
  AND codigo <> 99
ORDER BY codigo
"""

# Registro no dicionário QUERIES (será adicionado abaixo junto aos demais)


# ---------------------------------------------------------------------------
# Queries do PCLANC (lançamentos)
# ---------------------------------------------------------------------------
QUERY_VERIFICAR_LANCAMENTO_NUMNOTA = """
SELECT RECNUM, NUMNOTA, CODFILIAL, CODCONTA, VALOR
FROM PCLANC
WHERE NUMNOTA = :numnota
    AND CODFILIAL = :codfilial
    AND CODCONTA = :codconta
    AND ROWNUM = 1
"""

QUERY_VERIFICAR_LANCAMENTO_NUMTRANS = """
SELECT RECNUM, NUMTRANSVENDA, CODCONTA, VALOR
FROM PCLANC
WHERE NUMTRANSVENDA = :numtransvenda
    AND CODCONTA = :codconta
    AND ROWNUM = 1
"""

QUERY_PROXIMO_LANCAMENTO = """
SELECT NVL(PROXNUMLANC, 1) PROXNUMLANC
FROM PCCONSUM
FOR UPDATE
"""

QUERY_ATUALIZAR_PROXIMO_LANCAMENTO = """
UPDATE PCCONSUM
SET PROXNUMLANC = :prox_num + 1
"""

QUERY_INSERT_PCLANC = """
INSERT INTO PCLANC (
    RECNUM, DTLANC, HISTORICO, DUPLIC, LOCALIZACAO, CODFILIAL,
    INDICE, NUMCHEQUE, TIPOLANC, TIPOPARCEIRO, NOMEFUNC, ASSINATURA,
    TIPOPAGTO, NUMDVDESTDOC, NUMCODBARRA, HISTORICO2, MOEDA, DVAG,
    PORTADORCHEQUE, NUMDIIMPORTACAO, ADIANTAMENTO, NFSERVICO, PREST,
    BOLETO, PAGTONOMEDOCLIENTE, OBSBLOQ, AGENDAMENTO, NUMCONTRATOCAMBIO,
    IDCONTROLEEMBARQUE, FORMAPGTO, CODROTINACAD, NUMTRANSVENDA, DTMOEDA, CODROTINAALT,
    PARCELA, NUMNOTA, CODFORNEC, VLRUTILIZADOADIANTFORNEC, TIPOSERVICO,
    IDENTIFICADORFGTS, LACREDIGCONECSOCIAL, OPCAOPAGAMENTOIPVA,
    UTILIZOURATEIOCONTA, PRCRATEIOUTILIZADO, VALOR, CODCONTA,
    RECNUMPRINC, DTVENC, DTEMISSAO, DTCOTACAO, DTCOMPETENCIA,
    DTAGENDAMENTO, FORNECEDOR, REINFEVENTOR4040, PROVPARCEMP, AGRUPADO
) VALUES (
    :RECNUM, :DTLANC, :HISTORICO, :DUPLIC, :LOCALIZACAO, :CODFILIAL,
    :INDICE, :NUMCHEQUE, :TIPOLANC, :TIPOPARCEIRO, :NOMEFUNC, :ASSINATURA,
    :TIPOPAGTO, :NUMDVDESTDOC, :NUMCODBARRA, :HISTORICO2, :MOEDA, :DVAG,
    :PORTADORCHEQUE, :NUMDIIMPORTACAO, :ADIANTAMENTO, :NFSERVICO, :PREST,
    :BOLETO, :PAGTONOMEDOCLIENTE, :OBSBLOQ, :AGENDAMENTO, :NUMCONTRATOCAMBIO,
    :IDCONTROLEEMBARQUE, :FORMAPGTO, :CODROTINACAD, :NUMTRANSVENDA, :DTMOEDA, :CODROTINAALT,
    :PARCELA, :NUMNOTA, :CODFORNEC, :VLRUTILIZADOADIANTFORNEC, :TIPOSERVICO,
    :IDENTIFICADORFGTS, :LACREDIGCONECSOCIAL, :OPCAOPAGAMENTOIPVA,
    :UTILIZOURATEIOCONTA, :PRCRATEIOUTILIZADO, :VALOR, :CODCONTA,
    :RECNUMPRINC, :DTVENC, :DTEMISSAO, :DTCOTACAO, :DTCOMPETENCIA,
    :DTAGENDAMENTO, :FORNECEDOR, :REINFEVENTOR4040, :PROVPARCEMP, :AGRUPADO
)
"""

QUERY_ATUALIZAR_BAIXA_PCLANC = """
UPDATE PCLANC
SET HISTORICO2 = HISTORICO2 || ' | BAIXA INTEGRACAO: ' || TO_CHAR(SYSDATE, 'DD/MM/YYYY')
WHERE RECNUM = :numlanc
"""

# ---------------------------------------------------------------------------
# Queries de RECONCILIAÇÃO PCLANC (17/08/2026)
# ---------------------------------------------------------------------------
# - sincronizar_status_pagamento_pclanc: quando PCLANC.DTPAGTO estiver
#   preenchido, marca LancamentoWinthor status='PAGO' e propaga
#   GuiaGNRE.status='PAGA'.
# - excluir_lancamento_nao_pago: EXCLUSIVO p/ notas CANCELADAS
#   (PCNFSAID.DTCANCEL IS NOT NULL) e NÃO pagas (DTPAG IS NULL).
#
# CORREÇÃO 17/08/2026 (brecha): NUMTRANSVENDA NÃO é a chave da PCLANC —
# a chave real é RECNUM, que já está gravado no SQLite como
# LancamentoWinthor.numlanc. As consultas de reconciliação/exclusão
# passam a operar POR RECNUM (não por NUMTRANSVENDA+CODCONTA), evitando
# pegar linhas de contas/lançamentos errados da mesma transação.
QUERY_VERIFICAR_DTPAGTO_PCLANC = """
SELECT RECNUM
      ,NUMTRANSVENDA
      ,CODCONTA
      ,DTPAGTO
      ,DTVENC
FROM PCLANC
WHERE RECNUM = :recnum
"""

QUERY_DELETE_PCLANC_NAO_PAGO = """
DELETE FROM PCLANC
WHERE RECNUM = :recnum
  AND DTPAGTO IS NULL
"""

# ---------------------------------------------------------------------------
# Query: verificação de EXISTÊNCIA de lançamentos no PCLANC (18/08/2026)
# ---------------------------------------------------------------------------
# CORREÇÃO DO FALSO-POSITIVO: a badge "PCLANC" e o botão de exclusão na tela
# /notas eram exibidos com base APENAS no SQLite (LancamentoWinthor.status !=
# 'CANCELADO'), sem consultar o Oracle. Quando a linha do PCLANC era excluída
# manualmente no ERP (ou o commit do SQLite falhava após o DELETE no Oracle),
# o registro local permanecia ABERTO → falso-positivo.
#
# Esta query consulta o PCLANC POR RECNUM (chave real) e retorna apenas os
# RECNUMs que EXISTEM de fato na tabela. Usada para filtrar a contagem de
# lançamentos ativos exibida na tela. SOMENTE LEITURA.
#
# O placeholder {recnums} é substituído por bind variables dinâmicas
# (:recnum_0, :recnum_1, ...) — mesmo padrão de filiais em winthor_sync.
QUERY_VERIFICAR_EXISTENCIA_PCLANC = """
SELECT RECNUM
      ,DTPAGTO
FROM PCLANC
WHERE RECNUM IN ({recnums})
"""


# ---------------------------------------------------------------------------
# Queries: fornecedor SEFAZ da UF no PCFORNEC (23/11/2026) — SOMENTE LEITURA
# ---------------------------------------------------------------------------
# O CNPJ entra sempre só com dígitos: no Winthor o CGC é gravado COM máscara
# ("27.080.571/0001-30") e o mesmo CNPJ aparece em cadastros históricos
# (ex.: ES 15515, excluído em 03/03/2026, convive com o 800479 ativo). Por
# isso a comparação normaliza os dois lados e a query devolve TODOS os
# cadastros com aquele CNPJ — quem decide é o serviço de vínculo.
#
# DTEXCLUSAO é devolvida (e não filtrada) de propósito: o serviço precisa
# saber distinguir "não existe" de "existe, mas foi excluído no ERP".
QUERY_BUSCAR_FORNECEDOR_POR_CNPJ = """
SELECT CODFORNEC
      ,FORNECEDOR
      ,CGC
      ,DTEXCLUSAO
FROM PCFORNEC
WHERE REGEXP_REPLACE(NVL(CGC, ' '), '[^0-9]', '') = :cnpj
ORDER BY CODFORNEC
"""

QUERY_BUSCAR_FORNECEDOR_POR_CODIGO = """
SELECT CODFORNEC
      ,FORNECEDOR
      ,CGC
      ,DTEXCLUSAO
FROM PCFORNEC
WHERE CODFORNEC = :codfornec
"""


# ---------------------------------------------------------------------------
# Metadados do registry
# ---------------------------------------------------------------------------
QUERIES = {
    'sync_notas': {
        'grupo': 'Sincronização',
        'nome': 'Sincronização de Notas DIFAL',
        'descricao': (
            'Notas de saída com DIFAL positivo (VLICMSPARTDEST > 0, '
            'VLICMSPARTREM > 0 ou VLFCPPART > 0), incluindo NF-e e '
            'conhecimentos de transporte. Agrupada por nota.'
        ),
        'sql': QUERY_SYNC_NOTAS,
        # Filiais são bind variables DINÂMICAS (:filial_0, :filial_1, ...)
        # geradas em winthor_sync.sincronizar_notas_difal conforme a
        # lista de filiais configuradas em /configuracao/filiais.
        'bind_vars': ['filial_0', 'filial_1', 'filial_2', 'DATA1', 'DATA2'],
        'permissao': 'LEITURA',
    },
    'verificar_cancelamentos': {
        'grupo': 'Sincronização',
        'nome': 'Verificar Cancelamentos no Winthor',
        'descricao': (
            'Notas canceladas no Winthor (DTCANCEL preenchido dentro da '
            'janela configurada) comparadas com as notas ativas no banco '
            'local SQLite. NUMTRANSVENDA são bind variables DINÂMICAS '
            '(:ntv_0, :ntv_1, ...) geradas em winthor_sync'
            '.verificar_cancelamentos.'
        ),
        'sql': QUERY_VERIFICAR_CANCELAMENTOS,
        'bind_vars': ['data_limite', 'ntv_0', 'ntv_1', 'ntv_2'],
        'permissao': 'LEITURA',
    },
    'verificar_dtpagto_pclanc': {
        'grupo': 'Lançamento PCLANC',
        'nome': 'Verificar DTPAGTO no PCLANC',
        'descricao': (
            'Consulta o PCLANC por RECNUM (chave real da PCLANC, gravada '
            'como LancamentoWinthor.numlanc no SQLite) e retorna se o '
            'lançamento já foi pago (DTPAGTO preenchida). Usado para marcar '
            'LancamentoWinthor/GuiaGNRE como PAGO. SOMENTE LEITURA.'
        ),
        'sql': QUERY_VERIFICAR_DTPAGTO_PCLANC,
        'bind_vars': ['recnum'],
        'permissao': 'LEITURA',
    },
    'delete_pclanc_nao_pago': {
        'grupo': 'Lançamento PCLANC',
        'nome': 'DELETE no PCLANC (não pago)',
        'descricao': (
            'Exclui lançamento do PCLANC APENAS se DTPAGTO IS NULL (não '
            'pago). Permitido somente para notas CANCELADAS no Winthor. '
            'ESCRITA NO ORACLE - requer autorização explícita.'
        ),
        'sql': QUERY_DELETE_PCLANC_NAO_PAGO,
        'bind_vars': ['recnum'],
        'permissao': 'ESCRITA',
    },
    'verificar_existencia_pclanc': {
        'grupo': 'Lançamento PCLANC',
        'nome': 'Verificar Existência no PCLANC (por RECNUM)',
        'descricao': (
            'Consulta o PCLANC por RECNUM (chave real) e retorna apenas os '
            'RECNUMs que EXISTEM de fato na tabela. Usado para filtrar a '
            'contagem de lançamentos ativos exibida na tela /notas — evita '
            'falso-positivo da badge PCLANC quando a linha foi excluída '
            'manualmente no ERP. RECNUMs são bind variables DINÂMICAS '
            '(:recnum_0, :recnum_1, ...). SOMENTE LEITURA.'
        ),
        'sql': QUERY_VERIFICAR_EXISTENCIA_PCLANC,
        'bind_vars': ['recnum_0', 'recnum_1', 'recnum_2'],
        'permissao': 'LEITURA',
    },
    'buscar_notas_periodo': {
        'grupo': 'Sincronização',
        'nome': 'Busca Simplificada de Notas por Período',
        'descricao': (
            'Consulta enxuta de notas emitidas em um período (para o dashboard).'
        ),
        'sql': QUERY_NOTAS_PERIODO,
        'bind_vars': ['data_inicial', 'data_final'],
        'permissao': 'LEITURA',
    },
    'buscar_fornecedor_por_cnpj': {
        'grupo': 'Fornecedor SEFAZ',
        'nome': 'Fornecedor do ERP pelo CNPJ (PCFORNEC)',
        'descricao': (
            'Busca no PCFORNEC os fornecedores cujo CGC tem os dígitos do '
            'CNPJ da SEFAZ da UF (o CGC do ERP vem com máscara, por isso a '
            'comparação normaliza os dois lados). Devolve TODOS os '
            'cadastros, inclusive excluídos (DTEXCLUSAO), porque o vínculo '
            'da tela precisa distinguir "não existe" de "existe excluído" e '
            'de "mais de um cadastro com o mesmo CNPJ". SOMENTE LEITURA — '
            'o sistema nunca cria fornecedor no Oracle.'
        ),
        'sql': QUERY_BUSCAR_FORNECEDOR_POR_CNPJ,
        'bind_vars': ['cnpj'],
        'permissao': 'LEITURA',
    },
    'buscar_fornecedor_por_codigo': {
        'grupo': 'Fornecedor SEFAZ',
        'nome': 'Fornecedor do ERP pelo Código (PCFORNEC)',
        'descricao': (
            'Consulta o fornecedor apontado por CODFORNEC no cadastro da UF '
            'para conferir o CNPJ que ele realmente tem no ERP e se está '
            'ativo (DTEXCLUSAO IS NULL). SOMENTE LEITURA.'
        ),
        'sql': QUERY_BUSCAR_FORNECEDOR_POR_CODIGO,
        'bind_vars': ['codfornec'],
        'permissao': 'LEITURA',
    },
    'autenticar_pcempr': {
        'grupo': 'Autenticação',
        'nome': 'Autenticação de Usuário (PCEMPR)',
        'descricao': (
            'Valida credenciais de usuário do ERP na tabela PCEMPR, '
            'comparando a senha digitada com o retorno de DECRYPT(SENHABD, USUARIOBD). '
            'A senha nunca é armazenada em log.'
        ),
        'sql': QUERY_AUTENTICAR_PCEMPR,
        'bind_vars': ['usuariodb'],
        'permissao': 'LEITURA',
    },
    'listar_filiais': {
        'grupo': 'Configuração',
        'nome': 'Listar Filiais Ativas (PCFILIAL)',
        'descricao': (
            'Lista as filiais ativas do ERP (DTEXCLUSAO IS NULL), excluindo '
            'o código 99, ordenadas por código. Inclui dados do emitente '
            '(CNPJ, endereço, UF, município/IBGE) usados no XML GNRE. '
            'SOMENTE LEITURA.'
        ),
        'sql': QUERY_LISTAR_FILIAIS,
        'bind_vars': [],
        'permissao': 'LEITURA',
    },
    'verificar_lancamento_numnota': {
        'grupo': 'Lançamento PCLANC',
        'nome': 'Verificar Duplicidade por NUMNOTA+CODFILIAL+CODCONTA',
        'descricao': (
            'Verifica se já existe lançamento de DIFAL no PCLANC para a '
            'nota, evitando duplicidade.'
        ),
        'sql': QUERY_VERIFICAR_LANCAMENTO_NUMNOTA,
        'bind_vars': ['numnota', 'codfilial', 'codconta'],
        'permissao': 'LEITURA',
    },
    'verificar_lancamento_numtrans': {
        'grupo': 'Lançamento PCLANC',
        'nome': 'Verificar Duplicidade por NUMTRANSVENDA+CODCONTA',
        'descricao': (
            'Verifica se já existe lançamento no PCLANC pelo número da '
            'transação de venda (fallback da verificação por NUMNOTA).'
        ),
        'sql': QUERY_VERIFICAR_LANCAMENTO_NUMTRANS,
        'bind_vars': ['numtransvenda', 'codconta'],
        'permissao': 'LEITURA',
    },
    'get_proximo_lancamento': {
        'grupo': 'Lançamento PCLANC',
        'nome': 'Obter Próximo RECNUM (PCCONSUM)',
        'descricao': (
            'Bloqueia a tabela PCCONSUM (SELECT ... FOR UPDATE) e obtém o '
            'próximo número de lançamento. Executa UPDATE no Oracle - '
            'requer autorização explícita.'
        ),
        'sql': QUERY_PROXIMO_LANCAMENTO,
        'sql_2': QUERY_ATUALIZAR_PROXIMO_LANCAMENTO,
        'bind_vars': ['prox_num'],
        'permissao': 'ESCRITA',
    },
    'insert_pclanc': {
        'grupo': 'Lançamento PCLANC',
        'nome': 'INSERT no PCLANC',
        'descricao': (
            'Insere lançamento contábil de DIFAL no PCLANC do Winthor '
            'com bind variables conforme trace fornecido. '
            'ESCRITA NO ORACLE - requer autorização explícita.'
        ),
        'sql': QUERY_INSERT_PCLANC,
        'bind_vars': [
            'RECNUM', 'DTLANC', 'HISTORICO', 'DUPLIC', 'LOCALIZACAO',
            'CODFILIAL', 'INDICE', 'NUMCHEQUE', 'TIPOLANC', 'TIPOPARCEIRO',
            'NOMEFUNC', 'ASSINATURA', 'TIPOPAGTO', 'NUMDVDESTDOC',
            'NUMCODBARRA', 'HISTORICO2', 'MOEDA', 'DVAG', 'PORTADORCHEQUE',
            'NUMDIIMPORTACAO', 'ADIANTAMENTO', 'NFSERVICO', 'PREST', 'BOLETO',
            'PAGTONOMEDOCLIENTE', 'OBSBLOQ', 'AGENDAMENTO',
            'NUMCONTRATOCAMBIO', 'IDCONTROLEEMBARQUE', 'FORMAPGTO',
            'CODROTINACAD', 'NUMTRANSVENDA', 'DTMOEDA', 'CODROTINAALT', 'PARCELA', 'NUMNOTA',
            'CODFORNEC', 'VLRUTILIZADOADIANTFORNEC', 'TIPOSERVICO',
            'IDENTIFICADORFGTS', 'LACREDIGCONECSOCIAL', 'OPCAOPAGAMENTOIPVA',
            'UTILIZOURATEIOCONTA', 'PRCRATEIOUTILIZADO', 'VALOR', 'CODCONTA',
            'RECNUMPRINC', 'DTVENC', 'DTEMISSAO', 'DTCOTACAO',
            'DTCOMPETENCIA', 'DTAGENDAMENTO', 'FORNECEDOR',
            'REINFEVENTOR4040', 'PROVPARCEMP', 'AGRUPADO',
        ],
        'permissao': 'ESCRITA',
    },
    'atualizar_baixa_pclanc': {
        'grupo': 'Lançamento PCLANC',
        'nome': 'UPDATE de Baixa no PCLANC',
        'descricao': (
            'Registra no histórico do PCLANC a baixa informada pela '
            'integração. ESCRITA NO ORACLE - requer autorização explícita.'
        ),
        'sql': QUERY_ATUALIZAR_BAIXA_PCLANC,
        'bind_vars': ['numlanc'],
        'permissao': 'ESCRITA',
    },
}


# ---------------------------------------------------------------------------
# Utilidades de validação
# ---------------------------------------------------------------------------
def validar_bind_variables(sql: str) -> dict:
    """Valida bind variables de um SQL.

    Regras:
    - Todo ``:nome`` deve ser usado no corpo da query (sem ``::`` de casting).
    - Lista os bind variables encontrados (extraídos do texto).

    Returns:
        dict com ``valido`` (bool), ``bind_vars`` (list) e ``erros`` (list).
    """
    import re

    erros = []
    # Extrai bind variables nomeadas (Oracle usa :nome)
    # Ignora :: (cast PostgreSQL) e numeros isolados
    binds = re.findall(r'(?<!:):([A-Za-z_][A-Za-z0-9_]*)', sql)

    # Remove duplicatas preservando ordem
    binds_unicos = list(dict.fromkeys(binds))

    # Verificação básica: bind var não pode estar vazio
    for b in binds_unicos:
        if not b.strip():
            erros.append(f"Bind variable vazia encontrada: ':{b}'")

    return {
        'valido': len(erros) == 0,
        'bind_vars': binds_unicos,
        'erros': erros,
    }