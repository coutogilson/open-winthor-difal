"""Serviço de lançamento no PCLANC do Winthor."""
import oracledb
from datetime import datetime, date, timedelta

from app import db
from app.models.configuracao import FornecedorUF, ParametroLancamento, ConfiguracaoSistema
from app.models.guia_gnre import GuiaGNRE
from app.models.lancamento import LancamentoWinthor
from app.services.query_registry import (
    QUERY_VERIFICAR_LANCAMENTO_NUMNOTA,
    QUERY_VERIFICAR_LANCAMENTO_NUMTRANS,
    QUERY_PROXIMO_LANCAMENTO,
    QUERY_ATUALIZAR_PROXIMO_LANCAMENTO,
    QUERY_INSERT_PCLANC,
    QUERY_ATUALIZAR_BAIXA_PCLANC,
    QUERY_VERIFICAR_DTPAGTO_PCLANC,
    QUERY_DELETE_PCLANC_NAO_PAGO,
    QUERY_VERIFICAR_EXISTENCIA_PCLANC,
)
from app.services.config_runtime import obter_dias_vencimento
from app.services.sqlite_retry import commit_retry, transacao
from config.config import Config

# Teto de expressões numa lista IN do Oracle é 1.000 (ORA-01795) — mesmo
# fatiamento de winthor_sync.LIMITE_IN_ORACLE (09/12/2026).
LIMITE_IN_ORACLE = 900


class LancamentoWinthorService:
    """
    Serviço para geração de lançamentos contábeis no PCLANC do Winthor

    ATENÇÃO: Os métodos que executam INSERT/UPDATE no Oracle (produção)
    NÃO devem ser chamados sem autorização explícita.
    Todos os métodos de escrita possuem o parâmetro ``autorizar_escrita=False``
    por padrão — sem autorização, lançam PermissionError sem executar nada.
    A IA/sistema NUNCA executa escrita no Oracle por conta própria; somente
    o clique do usuário no sistema (botão "Lançar no PCLANC") aciona a
    escrita com ``autorizar_escrita=True``.
    """

    def __init__(self):
        self.connection = None

    def _verificar_autorizacao_escrita(self, autorizar_escrita: bool):
        """Valida se a escrita no Oracle (PCLANC) está autorizada.

        Regra de segurança mantida (ver .clinerules): a IA NUNCA executa
        INSERT/UPDATE/DELETE no Oracle por conta própria. Este guard bloqueia
        qualquer chamada sem ``autorizar_escrita=True`` explícito.
        """
        if not autorizar_escrita:
            raise PermissionError(
                'Escrita no Oracle (PCLANC) não autorizada. '
                'Para lançar no PCLANC via sistema, use o botão '
                '"Lançar no PCLANC" na interface (autorizar_escrita=True explícito).'
            )

    @staticmethod
    def _rollback_seguro(connection):
        """Executa rollback na conexão ORACLE apenas se ela existir.

        CORREÇÃO (18/08/2026): o fluxo automático (`_gerar_lancamentos_pendentes`)
        chegou a lançar ``'NoneType' object has no attribute 'rollback'`` quando
        ``self.connection`` estava ``None`` dentro de ``inserir_lancamento_difal``
        (o ``except`` chamava ``self.connection.rollback()`` com conexão nula).
        Este helper evita o ``AttributeError`` em qualquer bloco de exceção.
        """
        if connection is not None:
            try:
                connection.rollback()
            except Exception:
                pass

    def conectar(self):
        """Conecta ao Oracle usando Config (lê .env > secrets.toml > config.toml)"""
        try:
            self.connection = oracledb.connect(
                user=Config.ORACLE_USER,
                password=Config.ORACLE_PASSWORD,
                dsn=oracledb.makedsn(
                    host=Config.ORACLE_HOST,
                    port=Config.ORACLE_PORT,
                    service_name=Config.ORACLE_SERVICE
                )
            )
            return True
        except oracledb.Error as e:
            print(f"Erro Oracle: {e}")
            self.connection = None
            return False

    def fechar(self):
        """Fecha conexão"""
        if self.connection:
            self.connection.close()
            self.connection = None

    def get_proximo_lancamento(self, autorizar_escrita=False):
        """
        Obtém próximo número de lançamento (RECNUM)
        Bloqueia a tabela PCCONSUM para evitar concorrência

        ATENÇÃO: Executa UPDATE no Oracle - requer autorização.
        """
        self._verificar_autorizacao_escrita(autorizar_escrita)

        try:
            cursor = self.connection.cursor()

            # Bloquear e ler próximo número
            cursor.execute(QUERY_PROXIMO_LANCAMENTO)

            row = cursor.fetchone()
            prox_num = row[0] if row else 1

            # Atualizar próximo número
            cursor.execute(QUERY_ATUALIZAR_PROXIMO_LANCAMENTO, {'prox_num': prox_num})

            self.connection.commit()
            cursor.close()

            return prox_num

        except oracledb.Error as e:
            self._rollback_seguro(self.connection)
            raise Exception(f"Erro ao obter próximo lançamento: {e}")

    def verificar_lancamento_existente(self, numnota, codfilial, codconta, numtransvenda=None):
        """
        Verifica se já existe lançamento de DIFAL para a nota (SOMENTE LEITURA)

        Critérios de verificação:
        1. NUMNOTA + CODFILIAL + CODCONTA (se NUMNOTA não for nulo)
        2. NUMTRANSVENDA + CODCONTA (se NUMTRANSVENDA não for nulo)
        """
        try:
            cursor = self.connection.cursor()

            # Verificar por NUMNOTA + CODFILIAL + CODCONTA
            if numnota:
                cursor.execute(
                    QUERY_VERIFICAR_LANCAMENTO_NUMNOTA,
                    {
                        'numnota': numnota,
                        'codfilial': codfilial,
                        'codconta': codconta
                    }
                )

                row = cursor.fetchone()
                if row:
                    print(f"Lançamento existente encontrado: RECNUM={row[0]}, NUMNOTA={row[1]}")
                    return True, row[0]  # Existe, retorna RECNUM

            # Verificar por NUMTRANSVENDA + CODCONTA
            if numtransvenda:
                cursor.execute(
                    QUERY_VERIFICAR_LANCAMENTO_NUMTRANS,
                    {
                        'numtransvenda': numtransvenda,
                        'codconta': codconta
                    }
                )

                row = cursor.fetchone()
                if row:
                    print(f"Lançamento existente encontrado: RECNUM={row[0]}, NUMTRANSVENDA={row[1]}")
                    return True, row[0]  # Existe, retorna RECNUM

            cursor.close()
            return False, None  # Não existe

        except oracledb.Error as e:
            raise Exception(f"Erro ao verificar lançamento existente: {e}")

    def inserir_lancamento_difal(self, guia, autorizar_escrita=False):
        """
        Insere lançamento(s) de DIFAL no PCLANC.

        - Guia SIMPLES: 1 lançamento (da nota âncora, valor = valor da nota).
        - Guia CONSOLIDADA (tipoGnre=1): UM lançamento POR nota vinculada
          (25/08/2026 — PCLANC INDIVIDUAL): cada lançamento usa o NUMNOTA,
          NUMTRANSVENDA, DTEMISSAO/DTCOMPETENCIA e VALOR da própria nota,
          mantendo o mesmo código de barras/vencimento da guia (o pagamento é
          único; a contabilização é por nota, como seria sem o agrupamento).

        ATENÇÃO: Executa INSERT no Oracle (produção) - requer autorização explícita.
        """
        self._verificar_autorizacao_escrita(autorizar_escrita)

        try:
            # Notas do lançamento: guia simples → âncora; guia multi → todas
            if getattr(guia, 'is_multi', False):
                notas = guia.notas_vinculadas()
            else:
                notas = [guia.nota] if guia.nota else []

            if not notas:
                raise Exception(
                    f'Guia #{guia.id} sem notas vinculadas para lançamento no PCLANC.'
                )

            # Buscar configuração do fornecedor por UF
            fornecedor_uf = FornecedorUF.get_fornecedor_por_uf(guia.uf_favorecida)
            if not fornecedor_uf:
                raise Exception(f"Fornecedor não cadastrado para UF: {guia.uf_favorecida}")

            # Buscar parâmetros de lançamento
            params = ParametroLancamento.get_parametros()

            ultimo_recnum = None
            for nota in notas:
                recnum = self._inserir_lancamento_nota(
                    guia, nota, fornecedor_uf, params, autorizar_escrita
                )
                ultimo_recnum = recnum
            return ultimo_recnum

        except oracledb.Error as e:
            self._rollback_seguro(self.connection)
            db.session.rollback()
            error, = e.args
            raise Exception(f"Erro Oracle ao inserir lançamento: {error.code} - {error.message}")
        except Exception as e:
            self._rollback_seguro(self.connection)
            db.session.rollback()
            raise Exception(f"Erro ao inserir lançamento: {str(e)}")

    def _inserir_lancamento_nota(self, guia, nota, fornecedor_uf, params, autorizar_escrita):
        """Insere UM lançamento PCLANC para UMA nota (helper do inserir_lancamento_difal).

        Idempotente por nota: se o PCLANC já possui lançamento para a nota
        (NUMNOTA/CODFILIAL/CODCONTA ou NUMTRANSVENDA/CODCONTA), apenas registra
        o espelho local (LancamentoWinthor) quando ausente.
        """
        from app.services.fcp_separado import valores_gnre_para_nota

        # Valor individual da nota (mesma base do XML/guia: valores_gnre_para_nota)
        _, _, total_nota = valores_gnre_para_nota(nota)
        valor_nota = float(total_nota or 0)

        # Guia SIMPLES com acréscimo da UF (mínimo de pagamento do TO,
        # R$ 3,00): o lançamento registra o valor efetivamente pago — o
        # valor_total da guia, já ajustado pelo retorno da UF.
        if not getattr(guia, 'is_multi', False):
            valor_guia = float(getattr(guia, 'valor_total', None) or 0)
            if valor_guia > valor_nota:
                valor_nota = valor_guia

        # Verificar se já existe lançamento (por nota — PCLANC individual)
        existe, recnum_existente = self.verificar_lancamento_existente(
            numnota=nota.numnota,
            codfilial=nota.codfilial,
            codconta=fornecedor_uf.codconta,
            numtransvenda=nota.numtransvenda
        )

        if existe:
            print(f"Aviso: Lançamento já existe para nota {nota.numnota} - RECNUM: {recnum_existente}")

            # Registrar localmente se não estiver registrado (RECNUM é global)
            lancamento_existente = LancamentoWinthor.query.filter_by(
                numlanc=recnum_existente
            ).first()

            if not lancamento_existente:
                lancamento = LancamentoWinthor(
                    guia_id=guia.id,
                    nota_id=nota.id,
                    numlanc=recnum_existente,
                    codfilial=nota.codfilial,
                    valor=valor_nota,
                    status='ABERTO',
                    tipo='DIFAL'
                )
                db.session.add(lancamento)
                transacao(
                    lambda: None,
                    operacao='registrar o lançamento PCLANC já existente',
                )

            return recnum_existente

        # Obter próximo número de lançamento (herda a autorização de escrita)
        recnum = self.get_proximo_lancamento(autorizar_escrita=autorizar_escrita)

        # Preparar dados do lançamento
        # Apesar do campo DTLANC ser datetime no Oracle, os lançamentos
        # são todos DATE (sem hora) — conforme ajuste 12/08/2026.
        data_lancamento = date.today()
        # DTEMISSAO/DTCOMPETENCIA seguem a DATA DE EMISSÃO DA NOTA (sem hora)
        data_emissao_nota = (
            nota.data_emissao.date()
            if nota.data_emissao and hasattr(nota.data_emissao, 'date')
            else (nota.data_emissao or data_lancamento)
        )
        data_vencimento = (
            guia.data_vencimento
            if guia.data_vencimento
            else data_lancamento + timedelta(days=obter_dias_vencimento())
        )

        # Montar histórico
        historico = fornecedor_uf.historico_padrao or f"DIFAL - NOTA {nota.numnota} - UF {guia.uf_favorecida}"
        historico2 = f"GNRE: {guia.codigo_barras}" if guia.codigo_barras else ""

        # Executar INSERT no PCLANC (query centralizada no query_registry)
        cursor = self.connection.cursor()

        sql_insert = QUERY_INSERT_PCLANC

        # Preparar bind variables conforme trace fornecido (por nota)
        binds = {
            'RECNUM': recnum,
            'DTLANC': data_lancamento,
            'HISTORICO': historico[:100],  # Ajustar conforme tamanho do campo
            'DUPLIC': '1',
            'LOCALIZACAO': None,
            'CODFILIAL': nota.codfilial,
            'INDICE': 'A',
            'NUMCHEQUE': None,
            'TIPOLANC': params.tiplanc or 'C',
            'TIPOPARCEIRO': params.tipoparceiro or 'F',
            'NOMEFUNC': 'INTEGRACAO',  # Conforme ajuste 12/08/2026
            'ASSINATURA': None,
            'TIPOPAGTO': params.tipopagto or 'C',  # Conforme trace
            'NUMDVDESTDOC': None,
            'NUMCODBARRA': guia.codigo_barras[:44] if guia.codigo_barras else None,
            'HISTORICO2': historico2[:200] if historico2 else None,
            'MOEDA': params.moeda or 'R',
            'DVAG': params.dvag or '*',
            'PORTADORCHEQUE': None,
            'NUMDIIMPORTACAO': None,
            'ADIANTAMENTO': None,
            'NFSERVICO': None,
            'PREST': params.prest or 'N',
            'BOLETO': None,
            'PAGTONOMEDOCLIENTE': None,
            'OBSBLOQ': None,
            'AGENDAMENTO': None,
            'NUMCONTRATOCAMBIO': None,
            'IDCONTROLEEMBARQUE': None,
            'FORMAPGTO': '1',
            'CODROTINACAD': nota.numtransvenda,
            'NUMTRANSVENDA': nota.numtransvenda,
            'DTMOEDA': None,
            'CODROTINAALT': 'A',
            'PARCELA': '1',
            'NUMNOTA': nota.numnota,
            'CODFORNEC': fornecedor_uf.codfornec,
            'VLRUTILIZADOADIANTFORNEC': 0,
            'TIPOSERVICO': '9',
            'IDENTIFICADORFGTS': None,
            'LACREDIGCONECSOCIAL': 0,
            'OPCAOPAGAMENTOIPVA': 0,
            'UTILIZOURATEIOCONTA': 'N',
            'PRCRATEIOUTILIZADO': 100,  # 100%
            'VALOR': valor_nota,
            'CODCONTA': fornecedor_uf.codconta,
            'RECNUMPRINC': recnum,
            'DTVENC': data_vencimento,
            'DTEMISSAO': data_emissao_nota,
            'DTCOTACAO': None,
            'DTCOMPETENCIA': data_emissao_nota,
            'DTAGENDAMENTO': None,
            'FORNECEDOR': fornecedor_uf.fornecedor,
            'REINFEVENTOR4040': 'N',
            'PROVPARCEMP': params.provparcemp or 'N',
            'AGRUPADO': params.agrupado or 'N'
        }

        cursor.execute(sql_insert, binds)
        self.connection.commit()

        print(
            f"SUCESSO: Lançamento inserido no PCLANC: RECNUM={recnum}, "
            f"NUMNOTA={nota.numnota}, VALOR={valor_nota:.2f}"
        )

        # Registrar no banco local (espelho — com nota_id p/ PCLANC individual)
        lancamento_local = LancamentoWinthor(
            guia_id=guia.id,
            nota_id=nota.id,
            numlanc=recnum,
            codfilial=nota.codfilial,
            valor=valor_nota,
            data_lancamento=data_lancamento,
            data_vencimento=data_vencimento,
            status='ABERTO',
            tipo='DIFAL',
            synced_at=datetime.now()
        )
        db.session.add(lancamento_local)
        # Retry contra "database is locked": o Oracle acabou de ser escrito e
        # outro fluxo (backup automático / integração automática) pode estar
        # segurando o lock de escrita do SQLite neste instante. Este era o
        # ponto exato do erro "Erro ao inserir lancamento: (sqlite3.OperationalError)
        # database is locked" reportado em 14/09/2026. O retry refaz o bloco
        # inteiro (INSERT + commit) porque no SQLite o lock é pedido já no
        # primeiro comando de escrita.
        transacao(
            lambda: db.session.flush(),
            operacao='registrar o lançamento no espelho local (SQLite)',
        )

        cursor.close()
        return recnum

    def atualizar_baixa_pagamento(self, numlanc, data_pagamento, valor_pago, autorizar_escrita=False):
        """
        Atualiza lançamento como PAGO no PCLANC
        A baixa efetiva é feita pelo ERP, mas o sistema pode informar status

        ATENÇÃO: Executa UPDATE no Oracle (produção) - requer autorização explícita.
        """
        self._verificar_autorizacao_escrita(autorizar_escrita)

        try:
            cursor = self.connection.cursor()

            # Apenas atualiza campos informativos
            # A baixa real (baixa contábil) é feita pelo ERP
            cursor.execute(QUERY_ATUALIZAR_BAIXA_PCLANC, {'numlanc': numlanc})

            self.connection.commit()
            cursor.close()

            # Atualizar registro local
            lancamento = LancamentoWinthor.query.filter_by(numlanc=numlanc).first()
            if lancamento:
                lancamento.data_pagamento = data_pagamento
                lancamento.valor_pago = valor_pago
                lancamento.status = 'PAGO'
                lancamento.synced_at = datetime.now()
                commit_retry(operacao='informar a baixa do lançamento')

            print(f"SUCESSO: Baixa informada para lançamento RECNUM={numlanc}")
            return True

        except oracledb.Error as e:
            self._rollback_seguro(self.connection)
            raise Exception(f"Erro ao atualizar baixa: {e}")

    # ============================================================
    # RECONCILIAÇÃO PCLANC (17/08/2026)
    # ============================================================
    # - sincronizar_status_pagamento_pclanc: quando PCLANC.DTPAGTO estiver
    #   preenchido, marca LancamentoWinthor status='PAGO' e propaga
    #   GuiaGNRE.status='PAGA' (badge "Paga" na coluna GNRE).
    # - excluir_lancamento_nao_pago: EXCLUSIVO para notas CANCELADAS
    #   (PCNFSAID.DTCANCEL IS NOT NULL) e NÃO pagas (DTPAGTO IS NULL).
    #
    # CORREÇÃO 17/08/2026 (brecha): NUMTRANSVENDA NÃO é a chave da PCLANC.
    # A chave real é RECNUM, gravado no SQLite como LancamentoWinthor.numlanc.
    # As consultas de reconciliação/exclusão operam POR RECNUM (não por
    # NUMTRANSVENDA+CODCONTA), evitando pegar linhas de contas/lançamentos
    # errados da mesma transação. A TRAVA de COUNT(*) por NUMTRANSVENDA foi
    # REMOVIDA — a exclusão é pontual por RECNUM.
    # ============================================================

    def _obter_codconta(self, uf_favorecida):
        """Retorna a CODCONTA do fornecedor da UF (fallback Config.CODCONTA_PADRAO)."""
        fornecedor = FornecedorUF.get_fornecedor_por_uf(uf_favorecida)
        return fornecedor.codconta if fornecedor else Config.CODCONTA_PADRAO

    # ------------------------------------------------------------------
    # Lançamentos locais (SQLite) — espelho do PCLANC (17/08/2026)
    # ------------------------------------------------------------------
    def _get_lancamentos_ativos(self, nota_id):
        """Retorna lançamentos Winthor ATIVOS (status != 'CANCELADO') da nota.

        25/08/2026: o modelo ``LancamentoWinthor`` ganhou a coluna ``nota_id``
        (PCLANC INDIVIDUAL por nota nas guias consolidadas tipoGnre=1 — notas
        não-âncora não possuem GuiaGNRE própria, então o JOIN antigo por
        ``GuiaGNRE.nota_id`` não as encontrava). Busca pela coluna; fallback
        para o JOIN antigo quando ``nota_id`` é NULL (dados anteriores).
        """
        lancamentos = LancamentoWinthor.query.filter(
            LancamentoWinthor.nota_id == nota_id,
            LancamentoWinthor.status != 'CANCELADO'
        ).all()
        if lancamentos:
            return lancamentos
        # Fallback: linhas antigas (nota_id NULL) via JOIN GuiaGNRE.nota_id
        return (
            LancamentoWinthor.query
            .join(GuiaGNRE, GuiaGNRE.id == LancamentoWinthor.guia_id)
            .filter(
                GuiaGNRE.nota_id == nota_id,
                LancamentoWinthor.nota_id.is_(None),
                LancamentoWinthor.status != 'CANCELADO'
            )
            .all()
        )

    def _get_lancamentos_ativos_guia(self, guia_id):
        """Retorna lançamentos Winthor ATIVOS (status != 'CANCELADO') de UMA guia.

        Usado pelo cancelamento de guia individual — escopo por guia_id,
        sem afetar outras guias da mesma nota.
        """
        return (
            LancamentoWinthor.query
            .filter(LancamentoWinthor.guia_id == guia_id)
            .filter(LancamentoWinthor.status != 'CANCELADO')
            .all()
        )

    def excluir_lancamentos_guia(self, guia, autorizar_escrita=False):
        """
        Exclui do PCLANC os lançamentos NÃO pagos de UMA guia específica.

        Regras (25/08/2026):
        - Para cada LancamentoWinthor local ATIVO da guia (status != 'CANCELADO'):
            * PCLANC.DTPAGTO IS NULL → DELETE no PCLANC por RECNUM + marca local CANCELADO.
            * PCLANC.DTPAGTO preenchido (pago) → NÃO exclui; marca local PAGO
              e reporta em ``pagos`` (bloqueia cancelamento da guia).
            * Linha do PCLANC não existe mais → marca local CANCELADO
              (falso-positivo: estorno manual no ERP).
        - Sem lançamento local ativo → retorna SEM_LANCAMENTO sem tocar Oracle.

        Returns:
            dict: {acao, excluidos, pagos, mensagem}
        """
        self._verificar_autorizacao_escrita(autorizar_escrita)

        if guia is None:
            return {'acao': 'SEM_LANCAMENTO', 'excluidos': [], 'pagos': [],
                    'mensagem': 'Guia inválida.'}

        lancamentos_ativos = self._get_lancamentos_ativos_guia(guia.id)

        if not lancamentos_ativos:
            return {'acao': 'SEM_LANCAMENTO', 'excluidos': [], 'pagos': [],
                    'mensagem': f'Guia #{guia.id} sem lançamento PCLANC registrado.'}

        try:
            cursor = self.connection.cursor()
            excluidos = []
            pagos = []

            for lancamento in lancamentos_ativos:
                if not lancamento.numlanc:
                    continue

                recnum = int(lancamento.numlanc)
                cursor.execute(QUERY_VERIFICAR_DTPAGTO_PCLANC, {'recnum': recnum})
                row = cursor.fetchone()

                if not row:
                    print(
                        f"PCLANC não encontrado (estorno manual?) | guia={guia.id} | "
                        f"RECNUM={recnum} — marcando local como CANCELADO"
                    )
                    lancamento.status = 'CANCELADO'
                    lancamento.synced_at = datetime.now()
                    continue

                dtpag = self._para_date(row[3])  # DTPAGTO -> date

                if dtpag is not None:
                    lancamento.status = 'PAGO'
                    lancamento.data_pagamento = dtpag
                    lancamento.synced_at = datetime.now()
                    pagos.append(recnum)
                    continue

                cursor.execute(QUERY_DELETE_PCLANC_NAO_PAGO, {'recnum': recnum})
                self.connection.commit()
                print(f"SUCESSO: PCLANC excluído | guia={guia.id} | RECNUM={recnum}")
                lancamento.status = 'CANCELADO'
                lancamento.synced_at = datetime.now()
                commit_retry(operacao=f'marcar o lançamento {recnum} como CANCELADO')
                excluidos.append(recnum)

            cursor.close()
            commit_retry(operacao=f'atualizar os lançamentos da guia #{guia.id}')

            if pagos and excluidos:
                acao, mensagem = 'PARCIAL', (
                    f'Guia #{guia.id}: lançamento(s) PAGO(s) RECNUM={pagos} '
                    f'(não excluídos) e lançamento(s) RECNUM={excluidos} excluído(s).')
            elif pagos:
                acao, mensagem = 'PAGO', (
                    f'Guia #{guia.id}: lançamento(s) PCLANC PAGO(s) '
                    f'RECNUM={pagos} — cancelamento bloqueado.')
            elif excluidos:
                acao, mensagem = 'EXCLUIDO', (
                    f'Guia #{guia.id}: lançamento(s) PCLANC RECNUM={excluidos} '
                    f'excluído(s) (não pago).')
            else:
                acao, mensagem = 'SEM_LANCAMENTO', f'Guia #{guia.id} sem lançamento PCLANC pendente.'

            return {'acao': acao, 'excluidos': excluidos, 'pagos': pagos, 'mensagem': mensagem}

        except oracledb.Error as e:
            self._rollback_seguro(self.connection)
            raise Exception(f"Erro Oracle ao excluir lançamento PCLANC da guia #{guia.id}: {e}")
        except Exception as e:
            db.session.rollback()
            raise

    def verificar_lancamentos_validos(self, recnums):
        """
        Verifica quais RECNUMs EXISTEM de fato no PCLANC (SOMENTE LEITURA).

        CORREÇÃO 18/08/2026 (falso-positivo): a badge "PCLANC" e o botão de
        exclusão na tela /notas eram exibidos com base APENAS no SQLite
        (LancamentoWinthor.status != 'CANCELADO'), sem consultar o Oracle.
        Quando a linha do PCLANC era excluída manualmente no ERP (ou o commit
        do SQLite falhava após o DELETE no Oracle), o registro local
        permanecia ABERTO → falso-positivo.

        Este método consulta o PCLANC POR RECNUM (chave real) em queries IN
        fatiadas em lotes de 900 (teto ORA-01795) e retorna o conjunto de
        RECNUMs que existem de fato.

        Args:
            recnums: iterável de RECNUMs (int) a verificar.

        Returns:
            set: conjunto de RECNUMs (int) que existem no PCLANC.
                 Vazio se nenhum existir ou se a conexão falhar.
        """
        if not recnums:
            return set()

        # Deduplica e converte para int
        recnums_unicos = sorted({int(r) for r in recnums if r is not None})

        if not recnums_unicos:
            return set()

        try:
            # Bind variables dinâmicas (:recnum_0, ...) EM LOTES de 900 —
            # lista IN acima de 1.000 expressões é ORA-01795 no Oracle
            # (hoje o uso é por página de listagem, mas o teto não pode ser
            # a primeira fronteira de erro desta consulta).
            existentes = set()
            cursor = self.connection.cursor()
            for inicio in range(0, len(recnums_unicos), LIMITE_IN_ORACLE):
                lote = recnums_unicos[inicio:inicio + LIMITE_IN_ORACLE]
                placeholders = ','.join(
                    [f':recnum_{i}' for i in range(len(lote))]
                )
                query = QUERY_VERIFICAR_EXISTENCIA_PCLANC.format(
                    recnums=placeholders
                )

                params = {}
                for i, recnum in enumerate(lote):
                    params[f'recnum_{i}'] = recnum

                cursor.execute(query, params)
                for row in cursor.fetchall():
                    existentes.add(int(row[0]))

            cursor.close()
            return existentes

        except oracledb.Error as e:
            # Falha de conexão/consulta — retorna vazio (fallback seguro:
            # a tela não exibe badge/botão se não conseguir confirmar)
            print(f"Erro Oracle ao verificar existência PCLANC: {e}")
            return set()
        except Exception as e:
            print(f"Erro ao verificar existência PCLANC: {e}")
            return set()

    @staticmethod
    def _para_date(valor):
        """Converte DTPAGTO (date/datetime/str) para objeto date.

        O python-oracledb retorna colunas DATE como datetime, mas o valor
        pode chegar como str (ex.: '2026-08-12'). As colunas SQLite
        data_pagamento (Date e DateTime) NAO aceitam string - gravar a
        string causa TypeError. A conversao e obrigatoria antes de persistir.
        """
        if valor is None:
            return None
        if isinstance(valor, datetime):
            return valor.date()
        if isinstance(valor, date):
            return valor
        if isinstance(valor, str):
            try:
                return datetime.strptime(valor.strip(), '%Y-%m-%d').date()
            except (ValueError, TypeError):
                return None
        return None

    def sincronizar_status_pagamento_pclanc(self, nota, autorizar_escrita=False):
        """
        Sincroniza o status de pagamento de uma nota consultando o PCLANC.

        Quando ``PCLANC.DTPAGTO`` estiver PREENCHIDO (lançamento pago no ERP):
          - Marca ``LancamentoWinthor.status='PAGO'`` (+ data_pagamento/valor_pago);
          - Propaga ``GuiaGNRE.status='PAGA'`` (badge "Paga" na coluna GNRE).

        Quando ``DTPAGTO`` estiver NULO, NÃO altera nada (apenas informa).

        CORREÇÃO 17/08/2026 (brecha): NUMTRANSVENDA NÃO é a chave da PCLANC.
        A chave real é RECNUM, gravado no SQLite como ``LancamentoWinthor.numlanc``.
        Este método busca os lançamentos LOCAIS ativos da nota e consulta o
        PCLANC POR RECNUM — não mais por NUMTRANSVENDA+CODCONTA.

        Args:
            nota: instância de NotaFiscal (com numtransvenda).
            autorizar_escrita: obrigatório True para qualquer escrita Oracle.
                Aqui a escrita é local (SQLite); o parâmetro é mantido por
                simetria com o guard de segurança dos demais métodos.

        Returns:
            dict: {'status': 'PAGO'|'ABERTO'|'SEM_LANCAMENTO',
                   'recnum': int|None, 'mensagem': str}
        """
        if nota is None or not nota.numtransvenda:
            return {
                'status': 'SEM_LANCAMENTO',
                'recnum': None,
                'mensagem': f'Nota {getattr(nota, "numnota", "?")} sem NUMTRANSVENDA.',
            }

        # ---- Lançamentos LOCAIS ativos da nota (espelho do PCLANC) ----
        lancamentos_ativos = self._get_lancamentos_ativos(nota.id)

        if not lancamentos_ativos:
            return {
                'status': 'SEM_LANCAMENTO',
                'recnum': None,
                'mensagem': f'Nota {nota.numnota} sem lançamento PCLANC registrado.',
            }

        # 25/08/2026 (PCLANC individual): inclui os DEMAIS lançamentos da(s)
        # mesma(s) guia(s) — o pagamento da guia consolidada (tipoGnre=1) paga
        # TODAS as notas vinculadas, então todos os lançamentos da guia devem
        # ser sincronizados juntos (não apenas os da nota que disparou).
        guia_ids = {l.guia_id for l in lancamentos_ativos if l.guia_id}
        ids_vistos = {l.id for l in lancamentos_ativos}
        for gid in guia_ids:
            for l in self._get_lancamentos_ativos_guia(gid):
                if l.id not in ids_vistos:
                    lancamentos_ativos.append(l)
                    ids_vistos.add(l.id)

        codconta = self._obter_codconta(nota.uf_destino)

        try:
            cursor = self.connection.cursor()
            resultado = {'status': 'ABERTO', 'recnum': None, 'mensagem': ''}
            data_pagamento = None  # dtpag do lançamento PAGO (para propagar à guia)

            for lancamento in lancamentos_ativos:
                if not lancamento.numlanc:
                    continue

                recnum = int(lancamento.numlanc)

                # Consulta o PCLANC POR RECNUM (chave real)
                cursor.execute(
                    QUERY_VERIFICAR_DTPAGTO_PCLANC,
                    {'recnum': recnum}
                )
                row = cursor.fetchone()

                if not row:
                    # Linha do PCLANC não existe mais (ex.: estorno manual no ERP)
                    continue

                dtpag = self._para_date(row[3])  # DTPAGTO -> date (evita TypeError SQLite)

                if dtpag is None:
                    resultado['status'] = 'ABERTO'
                    resultado['recnum'] = recnum
                    resultado['mensagem'] = 'DTPAGTO nulo — lançamento em aberto.'
                    continue

                # ---- DTPAG preenchido => PAGO ----
                print(
                    f"PCLANC pago | NOTA={nota.numnota} | RECNUM={recnum} | "
                    f"DTPAG={dtpag}"
                )

                # Marca LançamentoWinthor local como PAGO
                lancamento.status = 'PAGO'
                lancamento.data_pagamento = dtpag  # já é date via _para_date
                lancamento.synced_at = datetime.now()

                resultado['status'] = 'PAGO'
                resultado['recnum'] = recnum
                resultado['mensagem'] = 'PCLANC.DTPAGTO preenchido — marcado PAGO.'
                data_pagamento = dtpag

            cursor.close()

            if resultado.get('status') == 'PAGO' and data_pagamento:
                # Propaga PAGA apenas para guias PAGABLES (EMITIDA/PENDENTE/
                # EM_PROCESSAMENTO/SEM_GNRE). NUNCA marcar PAGA uma guia CANCELADA,
                # ERRO ou ABAIXO_MINIMO (históricas de cancelamentos/reintegrações)
                # — isto inflava a contabilidade de guias pagadas (nota cancelada +
                # reintegrada deixava guia antiga CANCELADA e nova EMITIDA AMBAS PAGA).
                guias_nota = GuiaGNRE.query.filter(
                    GuiaGNRE.nota_id == nota.id,
                    GuiaGNRE.status.in_(['EMITIDA', 'PENDENTE', 'EM_PROCESSAMENTO', 'SEM_GNRE'])
                ).all()
                for guia in guias_nota:
                    guia.status = 'PAGA'
                    if not guia.data_pagamento:
                        guia.data_pagamento = (
                            datetime.combine(data_pagamento, datetime.min.time())
                        )

                # Commit imediato (com retry): encerra a transação de escrita
                # local ainda dentro do round-trip desta nota, em vez de
                # mantê-la aberta durante as consultas Oracle das notas
                # seguintes (era a causa do lock longo do SQLite).
                commit_retry(operacao='marcar a guia como PAGA')

            return resultado

        except oracledb.Error as e:
            raise Exception(f"Erro Oracle ao sincronizar status PCLANC: {e}")

    def excluir_lancamento_nao_pago(self, nota, autorizar_escrita=False):
        """
        Exclui do PCLANC os lançamentos de UMA nota CANCELADA e NÃO pagos.

        CORREÇÃO 17/08/2026 (brecha): NUMTRANSVENDA NÃO é a chave da PCLANC.
        A chave real é RECNUM, gravado no SQLite como ``LancamentoWinthor.numlanc``.
        Este método itera sobre os lançamentos LOCAIS ATIVOS da nota e opera
        POR RECNUM — a TRAVA de COUNT(*) por NUMTRANSVENDA foi REMOVIDA,
        pois a exclusão agora é pontual por RECNUM (cada linha do PCLANC é
        tratada individualmente).

        Regras (17/08/2026):
        - EXCLUSIVO para notas CANCELADAS no Winthor (quem chama — o
          GNREIntegracaoService — só chama após verificar_cancelamentos).
        - Para cada ``LancamentoWinthor`` local ATIVO (status != 'CANCELADO'):
            * ``PCLANC.DTPAGTO IS NULL`` → DELETE no PCLANC por RECNUM
              + marca local ``CANCELADO``.
            * ``PCLANC.DTPAGTO`` preenchido → NÃO exclui; marca local ``PAGO``
              + propaga ``GuiaGNRE.status='PAGA'``.
        - Sem lançamento local ativo → retorna ``SEM_LANCAMENTO`` sem tocar Oracle.

        Args:
            nota: instância de NotaFiscal CANCELADA.
            autorizar_escrita: obrigatório True para executar o DELETE.

        Returns:
            dict: {
                'acao': 'EXCLUIDO'|'PAGO'|'MANUAL'|'SEM_LANCAMENTO'|'PARCIAL',
                'recnum': int|None,
                'mensagem': str,
            }
        """
        self._verificar_autorizacao_escrita(autorizar_escrita)

        if nota is None:
            return {
                'acao': 'SEM_LANCAMENTO',
                'recnum': None,
                'mensagem': 'Nota inválida.',
            }

        # ---- Lançamentos LOCAIS ativos da nota (espelho do PCLANC) ----
        lancamentos_ativos = self._get_lancamentos_ativos(nota.id)

        if not lancamentos_ativos:
            return {
                'acao': 'SEM_LANCAMENTO',
                'recnum': None,
                'mensagem': f'Nota {nota.numnota} sem lançamento PCLANC registrado.',
            }

        try:
            cursor = self.connection.cursor()

            excluidos = []
            pagos = []

            for lancamento in lancamentos_ativos:
                if not lancamento.numlanc:
                    continue

                recnum = int(lancamento.numlanc)

                # Consulta o PCLANC POR RECNUM (leitura de DTPAGTO)
                cursor.execute(QUERY_VERIFICAR_DTPAGTO_PCLANC, {'recnum': recnum})
                row = cursor.fetchone()

                if not row:
                    # Linha do PCLANC não existe mais (ex.: estorno manual no ERP).
                    # CORREÇÃO 18/08/2026 (falso-positivo): marca o lançamento
                    # local como CANCELADO para o SQLite deixar de acusar um
                    # lançamento que já não existe na PCLANC (evita badge/botão
                    # de exclusão indevidos na tela /notas).
                    print(
                        f"PCLANC não encontrado (estorno manual?) | nota={nota.numnota} | "
                        f"RECNUM={recnum} — marcando local como CANCELADO"
                    )
                    lancamento.status = 'CANCELADO'
                    lancamento.synced_at = datetime.now()
                    continue

                dtpag = self._para_date(row[3])  # DTPAGTO -> date

                # ---- DTPAGTO preenchido: NÃO exclui (já paga) ----
                if dtpag is not None:
                    # Marca local como PAGO + propaga guia PAGA
                    lancamento.status = 'PAGO'
                    lancamento.data_pagamento = dtpag
                    lancamento.synced_at = datetime.now()
                    pagos.append(recnum)
                    continue

                # ---- DTPAGTO IS NULL: DELETE pontual por RECNUM ----
                cursor.execute(QUERY_DELETE_PCLANC_NAO_PAGO, {'recnum': recnum})
                self.connection.commit()

                print(
                    f"SUCESSO: PCLANC excluído | nota={nota.numnota} | "
                    f"RECNUM={recnum} (nota CANCELADA e não paga)"
                )

                lancamento.status = 'CANCELADO'
                lancamento.synced_at = datetime.now()
                excluidos.append(recnum)

            cursor.close()

            # ---- Se houve pagos, propaga guia PAGA ----
            # SÓ para guias PAGABLES (EMITIDA/PENDENTE/EM_PROCESSAMENTO/
            # SEM_GNRE); nunca marcar PAGA guias CANCELADA/ERRO/ABAIXO_MINIMO.
            if pagos:
                guias_nota = GuiaGNRE.query.filter(
                    GuiaGNRE.nota_id == nota.id,
                    GuiaGNRE.status.in_(['EMITIDA', 'PENDENTE', 'EM_PROCESSAMENTO', 'SEM_GNRE'])
                ).all()
                for guia in guias_nota:
                    guia.status = 'PAGA'
                    if not guia.data_pagamento:
                        guia.data_pagamento = datetime.utcnow()

            commit_retry(operacao='atualizar os lançamentos PCLANC da nota')

            # ---- Se pelo menos um lançamento foi excluído, marca guias CANCELADAS ----
            if excluidos:
                guias_nota = GuiaGNRE.query.filter_by(nota_id=nota.id).filter(
                    GuiaGNRE.status != 'CANCELADA',
                    GuiaGNRE.status != 'PAGA',
                ).all()
                for guia in guias_nota:
                    guia.status = 'CANCELADA'
                    guia.motivo_cancelamento = (
                        f"Nota {nota.numnota} cancelada e lançamento(s) PCLANC "
                        f"(RECNUM={', '.join(map(str, excluidos))}) excluído(s)"
                    )
                    # Limpa campos de cobrança (UNIQUE no banco — impede nova
                    # impressão/visualização do boleto de uma guia cancelada)
                    guia.codigo_barras = None
                    guia.linha_digitavel = None
                    guia.qrcode_payload = None

            commit_retry(operacao='cancelar as guias da nota cancelada')

            if excluidos:
                return {
                    'acao': 'EXCLUIDO',
                    'recnum': excluidos[0],
                    'mensagem': (
                        f'Lançamento(s) PCLANC RECNUM={excluidos} da nota '
                        f'{nota.numnota} excluído(s) (nota cancelada e não paga). '
                        f'Guias da nota marcadas como CANCELADAS.'
                    ),
                }

            if pagos:
                return {
                    'acao': 'PAGO',
                    'recnum': pagos[0],
                    'mensagem': (
                        f'Nota {nota.numnota} já foi PAGA no PCLANC '
                        f'(RECNUM={pagos}) — não excluída.'
                    ),
                }

            return {
                'acao': 'SEM_LANCAMENTO',
                'recnum': None,
                'mensagem': f'Nota {nota.numnota} sem lançamento PCLANC pendente.',
            }

        except oracledb.Error as e:
            self._rollback_seguro(self.connection)
            raise Exception(f"Erro Oracle ao excluir lançamento PCLANC: {e}")
        except Exception as e:
            db.session.rollback()
            raise
