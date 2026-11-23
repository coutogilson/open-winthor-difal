-- ============================================================================
-- INTEGRACAO DIFAL -> PCLANC (Winthor/Oracle)
-- ============================================================================
-- Script de referencia para lancamento MANUAL (DBeaver / SQL Editor)
-- das guias GNRE (EMITIDA) e SEM_GNRE (ES/SP) na tabela PCLANC.
--
-- FLUXO SEGURO (commit controlado) - ordem ajustada 12/08/2026:
--   1. Conferencia de duplicidade (PCLANC)
--   3. Conferencia do fornecedor SEFAZ da UF (PCFORNEC)
--   2. Conferencia do proximo RECNUM (PCCONSUM - SELECT FOR UPDATE)
--   6. UPDATE PCCONSUM (reserva o numero ANTES do INSERT)
--   4. INSERT no PCLANC (SEM COMMIT)
--   5. Validacao do INSERT (SELECT na mesma sessao)
--   7. COMMIT controlado
--   8. Conferencia pos-commit
--
-- ATENCAO (regras de seguranca do .clinerules):
--   * NUNCA executar INSERT/UPDATE/DELETE no Oracle sem supervisao
--     explicita do usuario.
--   * Substitua os valores entre <...> pelos dados reais da nota/guia.
--
-- Atualizado: 12/08/2026
-- ============================================================================


-- ============================================================================
-- 1. CONFERENCIA DE DUPLICIDADE (LEITURA)
-- ============================================================================
-- Verifica se ja existe lancamento DIFAL para a nota (evita duplicidade).

SELECT RECNUM, NUMNOTA, CODFILIAL, CODCONTA, VALOR, NUMTRANSVENDA
FROM PCLANC
WHERE NUMNOTA = <NUMNOTA>
  AND CODFILIAL = <CODFILIAL>
  AND CODCONTA   = <CODCONTA>
  AND ROWNUM = 1;

-- Opcao B: por NUMTRANSVENDA (fallback)
-- Ajuste: NUMTRANSVENDA incluido no SELECT do passo 1 para o fallback funcionar.
SELECT RECNUM, NUMTRANSVENDA, CODCONTA, VALOR
FROM PCLANC
WHERE NUMTRANSVENDA = <NUMTRANSVENDA>
  AND CODCONTA      = <CODCONTA>
  AND ROWNUM = 1;


-- ============================================================================
-- 3. CONFERENCIA DO FORNECEDOR SEFAZ DA UF (LEITURA)
-- ============================================================================
SELECT CODFORNEC, FORNECEDOR
FROM PCFORNEC
WHERE CODFORNEC IN (800482, 800483, 800484, 800485, 800486, 800487,
                    800488, 800489, 800490, 800491, 800492, 800493,
                    800494, 800495, 800496, 800497, 800498, 800479);


-- ============================================================================
-- 2. CONFERENCIA DO PROXIMO RECNUM (LEITURA)
-- ============================================================================
-- SELECT FOR UPDATE: protege contra concorrencia (2 guias simultaneas).
SELECT PROXNUMLANC
FROM PCCONSUM
FOR UPDATE;


-- ============================================================================
-- 6. UPDATE PCCONSUM (incrementar contador - MESMA transacao)
-- ============================================================================
-- Reserva o numero ANTES do INSERT, para que o RECNUM fique garantido
-- mesmo em cenarios de concorrencia (dentro da mesma transacao).
UPDATE PCCONSUM
SET PROXNUMLANC = <RECNUM> + 1;


-- ============================================================================
-- 4. INSERT NO PCLANC (ESCRITA - EXECUTAR SEM COMMIT)
-- ============================================================================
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
    <RECNUM>,                     -- anotado no passo 2
    TO_CHAR(SYSDATE, 'YYYY-MM-DD'),          -- DTLANC (data atual, sem hora)
    'DIFAL - ICMS Diferencial de Aliquota',
    '1',                          -- DUPLIC
    NULL,
    <CODFILIAL>,
    'A',                          -- INDICE
    NULL,
    'C',                          -- TIPOLANC
    '<TIPOPARCEIRO>',             -- 'F' se fornecedor cadastrado; 'O' (outros) se nao
    'INTEGRACAO',                 -- NOMEFUNC
    NULL,
    'C',                          -- TIPOPAGTO
    NULL,
    '<CODIGO_BARRAS_44DIG>',      -- NUMCODBARRA
    'GNRE: <CODIGO_BARRAS>',
    'R',                          -- MOEDA
    '*',                          -- DVAG
    NULL,
    NULL,
    NULL,
    NULL,
    'N',                          -- PREST
    NULL,
    NULL,
    NULL,
    NULL,
    NULL,
    NULL,
    '1',                          -- FORMAPGTO
    <NUMTRANSVENDA>,              -- CODROTINACAD
    <NUMTRANSVENDA>,              -- NUMTRANSVENDA
    NULL,
    'A',                          -- CODROTINAALT
    '1',                          -- PARCELA
    <NUMNOTA>,
    <CODFORNEC_UF>,               -- ver passo 3
    0,
    '9',                          -- TIPOSERVICO
    NULL,
    0,
    0,
    'N',                          -- UTILIZOURATEIOCONTA
    100,                          -- PRCRATEIOUTILIZADO
    <VALOR_TOTAL>,
    '100018',                     -- CODCONTA padrao
    <RECNUM>,                     -- RECNUMPRINC
    TO_DATE('<DD/MM/AAAA>', 'DD/MM/YYYY'),  -- DTVENC
    TO_DATE('<DTEMISSAO>', 'YYYY-MM-DD'),   -- DTEMISSAO = data de emissao da nota (YYYY-MM-DD)
    NULL,
    TO_DATE('<DTCOMPETENCIA>', 'YYYY-MM-DD'), -- DTCOMPETENCIA = data de emissao da nota (YYYY-MM-DD)
    NULL,
    '<NOME_FORNECEDOR_UF>',       -- FORNECEDOR (SEFAZ da UF ou 'SEFAZ <UF> - DIFAL')
    'N',                          -- REINFEVENTOR4040
    'N',                          -- PROVPARCEMP
    'N'                           -- AGRUPADO
);


-- ============================================================================
-- 5. VALIDACAO DO INSERT (mesma sessao, ANTES do COMMIT)
-- ============================================================================
SELECT RECNUM, NUMNOTA, CODFILIAL, CODCONTA, CODFORNEC, VALOR,
       DTLANC, DTVENC, HISTORICO, FORNECEDOR, TIPOLANC, TIPOPARCEIRO
FROM PCLANC
WHERE RECNUM = <RECNUM>;


-- ============================================================================
-- 7. COMMIT controlado (SOMENTE apos validar o passo 5)
-- ============================================================================
COMMIT;


-- ============================================================================
-- 8. CONFERENCIA POS-COMMIT
-- ============================================================================
SELECT RECNUM, NUMNOTA, CODFILIAL, CODCONTA, CODFORNEC, VALOR,
       TO_CHAR(DTLANC, 'DD/MM/YYYY') DTLANC,
       TO_CHAR(DTVENC, 'DD/MM/YYYY') DTVENC,
       HISTORICO, HISTORICO2, NUMCODBARRA, FORNECEDOR, NUMTRANSVENDA
FROM PCLANC
WHERE RECNUM = <RECNUM>;

SELECT PROXNUMLANC FROM PCCONSUM;

-- Se algo der errado ANTES do COMMIT:
-- ROLLBACK;