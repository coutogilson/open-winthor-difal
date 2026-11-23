"""Teste de integração (SQLite real, rollback no final): agrupamento multi-documentos.

Cenário: 3 notas do MA abaixo do mínimo (R$ 6,00 cada), 1 nota do MA acima do
mínimo (R$ 12,00) e 1 nota do PR (sem valor mínimo).

Valida:
1. Dry run (dry_run=True) retorna precisa_agrupamento_ma=True + lista das notas;
2. Confirmação (dry_run=False) agrupa as 3 notas do MA em UMA guia is_multi=True
   (soma R$ 18,00 >= R$ 10,00), criando 3 vínculos N:N;
3. As notas normais (MA acima do mínimo + PR) seguem o fluxo de lotes normais;
4. Nenhuma nota é deixada ABAIXO_MINIMO (grupo atingiu o mínimo).

O envio ao portal é MOCKADO (emitir_lote_agrupado retorna sucesso) e TODAS as
alterações no banco são revertidas (rollback) ao final.

Execução:
    python -m unittest tests.test_gnre_multi_integracao -v
"""
import os
import sys
import unittest
from datetime import date, datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app, db  # noqa: E402
from app.models.nota_fiscal import NotaFiscal  # noqa: E402
from app.models.guia_gnre import GuiaGNRE, GuiaNotaVinculo  # noqa: E402
from app.models.lancamento import LancamentoWinthor  # noqa: E402

CHAVE_NFE_VALIDA = '35260812345678000190550010000010011234567890'


def _criar_nota(numnota, uf, valor_difal):
    nota = NotaFiscal(
        codfilial='1',
        numtransvenda=50000 + numnota,
        numnota=numnota,
        data_emissao=date(2026, 8, 5),
        valor_total=1000.0,
        cliente='CLIENTE TESTE',
        uf_destino=uf,
        chave_nfe=CHAVE_NFE_VALIDA,
        cnpj_cliente='12345678000190',
        ie_cliente='123456789',
        tipo_pessoa_fj='J',
        codibge_destino='2100000',
        cgc_filial='12345678000190',
        status='ATIVA',
        tem_difal=True,
        valor_difal_total=valor_difal,
        valor_fcp_total=0.0,
    )
    db.session.add(nota)
    return nota


class TestAgrupamentoMultiDocumentos(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.notas = []
        # 3 notas MA abaixo do mínimo
        for i in range(3):
            self.notas.append(_criar_nota(3001 + i, 'MA', 6.00))
        # 1 nota MA acima do mínimo
        self.notas.append(_criar_nota(3100, 'MA', 12.00))
        # 1 nota PR (sem mínimo configurado)
        self.notas.append(_criar_nota(3200, 'PR', 8.00))
        db.session.commit()

    def tearDown(self):
        db.session.rollback()  # limpa estado pendente de falhas anteriores
        # Remove APENAS guias/vínculos/notas DESTE teste — NUNCA dados de
        # produção/outros registros do banco (correção 25/08/2026: o teardown
        # apagava TODOS os vínculos de guias_notas_vinculos, destruindo os de
        # guias reais de outras execuções).
        ids = [n.id for n in self.notas if n.id]
        for v in GuiaNotaVinculo.query.filter(
            GuiaNotaVinculo.nota_id.in_(ids)
        ).all():
            db.session.delete(v)
        GuiaGNRE.query.filter(
            GuiaGNRE.nota_id.in_(ids)
        ).delete(synchronize_session=False)
        for n in self.notas:
            if n.id:
                db.session.delete(n)
        db.session.commit()
        self.ctx.pop()

    def test_dry_run_detecta_abaixo_minimo(self):
        from app.services.gnre_integracao_service import GNREIntegracaoService

        integracao = GNREIntegracaoService()
        ids = [n.id for n in self.notas]

        resultado = integracao.integrar_notas_em_lote_agrupado(ids, dry_run=True)
        self.assertTrue(resultado.get('precisa_agrupamento_ma'))
        self.assertEqual(len(resultado['notas_abaixo_minimo_ma']), 3)
        # Nada foi criado no dry run (apenas guias de OUTRAS notas do banco real)
        guias_criadas = GuiaGNRE.query.filter(
            GuiaGNRE.nota_id.in_([n.id for n in self.notas])
        ).count()
        self.assertEqual(guias_criadas, 0)

    def test_confirmado_agrupa_e_emite(self):
        from app.services.gnre_integracao_service import GNREIntegracaoService

        integracao = GNREIntegracaoService()
        ids = [n.id for n in self.notas]

        # Mock do portal (sucesso imediato — sem SOAP/30s)
        def _emitir_fake(guias, autorizar_envio=False):
            return [{
                'sucesso': True,
                'guia_id': g.id,
                # código de barras ÚNICO por guia (campo UNIQUE no SQLite)
                'codigo_barras': f'9999{g.id:0>40}',
                'linha_digitavel': '12345.67890 12345.678901 12345.678901 1 12340000001200',
                'qrcode_payload': '00020126580014br.gov.bcb.pix0136fake',
                'recibo': f'260000000000{g.id:0>4}',
            } for g in guias]

        integracao.gnre_service.emitir_lote_agrupado = _emitir_fake
        integracao.gnre_service.emitir_gnre_individual = lambda g, autorizar_envio=False: _emitir_fake([g])[0]

        resultado = integracao.integrar_notas_em_lote_agrupado(ids, dry_run=False)
        self.assertTrue(resultado['sucesso'], resultado)
        # 1 guia multi (3 abaixo R$6 + 1 acima R$12 do MESMO grupo MA) + 1 guia
        # normal (PR — UF sem mínimo)
        self.assertEqual(resultado['guias_multi'], 1, resultado)
        self.assertEqual(resultado['emitidas'], 2, resultado)

        # Guia multi: is_multi=True, soma 30.00 (6+6+6+12), 4 vínculos,
        # âncora = maior numnota (3100)
        guia_multi = GuiaGNRE.query.filter(
            GuiaGNRE.is_multi == True,  # noqa: E712
            GuiaGNRE.nota_id.in_([n.id for n in self.notas]),
        ).first()
        self.assertIsNotNone(guia_multi)
        self.assertEqual(float(guia_multi.valor_total), 30.00)
        self.assertEqual(guia_multi.status, 'EMITIDA')
        vinculos = GuiaNotaVinculo.query.filter_by(guia_id=guia_multi.id).all()
        self.assertEqual(len(vinculos), 4)
        self.assertEqual(guia_multi.nota.numnota, 3100)  # âncora = maior numnota
        # Apenas a nota PR (sem mínimo) foi emitida individualmente
        normais = GuiaGNRE.query.filter(
            GuiaGNRE.is_multi == False,  # noqa: E712
            GuiaGNRE.nota_id.in_([n.id for n in self.notas]),
        ).all()
        self.assertEqual(len(normais), 1)
        self.assertEqual(normais[0].nota.numnota, 3200)
        # Nenhuma guia ABAIXO_MINIMO (grupo atingiu o mínimo)
        self.assertEqual(
            GuiaGNRE.query.filter(
                GuiaGNRE.status == 'ABAIXO_MINIMO',
                GuiaGNRE.nota_id.in_([n.id for n in self.notas]),
            ).count(),
            0,
        )

    def test_uma_abaixo_mais_uma_acima_agrupam_juntas(self):
        """Cenário do usuário: MA R$ 6,00 + MA R$ 12,00 → UMA guia tipoGnre=1.

        Antes da correção, a nota acima do mínimo era emitida individualmente e
        a abaixo ficava reservada — perdendo a chance de agrupar as duas.
        """
        from app.services.gnre_integracao_service import GNREIntegracaoService

        integracao = GNREIntegracaoService()
        # Apenas 2 notas do MA no MESMO grupo: 3001 (R$ 6,00) + 3100 (R$ 12,00)
        selecionadas = [n for n in self.notas if n.numnota in (3001, 3100)]
        ids = [n.id for n in selecionadas]

        def _emitir_fake(guias, autorizar_envio=False):
            return [{
                'sucesso': True,
                'guia_id': g.id,
                'codigo_barras': f'8888{g.id:0>40}',
                'linha_digitavel': '12345.67890 12345.678901 12345.678901 1 12340000001200',
                'qrcode_payload': '00020126580014br.gov.bcb.pix0136fake',
                'recibo': f'270000000000{g.id:0>4}',
            } for g in guias]

        integracao.gnre_service.emitir_lote_agrupado = _emitir_fake
        integracao.gnre_service.emitir_gnre_individual = lambda g, autorizar_envio=False: _emitir_fake([g])[0]

        resultado = integracao.integrar_notas_em_lote_agrupado(ids, dry_run=False)
        self.assertTrue(resultado['sucesso'], resultado)
        self.assertEqual(resultado['guias_multi'], 1, resultado)
        self.assertEqual(resultado['emitidas'], 1, resultado)

        guia_multi = GuiaGNRE.query.filter(
            GuiaGNRE.is_multi == True,  # noqa: E712
            GuiaGNRE.nota_id.in_(ids),
        ).first()
        self.assertIsNotNone(guia_multi)
        self.assertEqual(float(guia_multi.valor_total), 18.00)  # 6 + 12
        vinculos = GuiaNotaVinculo.query.filter_by(guia_id=guia_multi.id).all()
        numnotas = sorted(v.nota.numnota for v in vinculos)
        self.assertEqual(numnotas, [3001, 3100])  # AMBAS na guia consolidada
        # Nenhuma guia individual/ABAIXO_MINIMO para as duas notas
        self.assertEqual(
            GuiaGNRE.query.filter(
                GuiaGNRE.nota_id.in_(ids),
                GuiaGNRE.status != 'EMITIDA',
            ).count(),
            0,
        )

    def test_grupo_insuficiente_reserva_abaixo_minimo(self):
        from app.services.gnre_integracao_service import GNREIntegracaoService

        # Remove as notas acima do mínimo — restam apenas 2 notas MA de R$ 6,00
        # num grupo (soma 12 >= 10 → ainda agrupa). Para forçar insuficiente,
        # deixa apenas UMA nota abaixo do mínimo.
        for n in self.notas:
            if n.numnota in (3002, 3003, 3100, 3200):
                db.session.delete(n)
        db.session.commit()

        integracao = GNREIntegracaoService()
        nota_restante = NotaFiscal.query.filter_by(numnota=3001).first()
        ids = [nota_restante.id]

        resultado = integracao.integrar_notas_em_lote_agrupado(ids, dry_run=False)
        # Sem emitir (grupo < 2 notas) — nota reservada como ABAIXO_MINIMO
        self.assertEqual(resultado['guias_multi'], 0)
        self.assertEqual(resultado['emitidas'], 0)
        reservada = GuiaGNRE.query.filter(
            GuiaGNRE.status == 'ABAIXO_MINIMO',
            GuiaGNRE.nota_id == nota_restante.id,
        ).first()
        self.assertIsNotNone(reservada)
        self.assertEqual(reservada.nota.numnota, 3001)


class TestPclancIndividualMulti(unittest.TestCase):
    """PCLANC INDIVIDUAL por nota na guia consolidada (tipoGnre=1).

    Valida (25/08/2026):
    1. ``inserir_lancamento_difal`` de uma guia multi cria UM lançamento POR
       nota vinculada (NUMNOTA/NUMTRANSVENDA/VALOR de cada nota; mesmo código
       de barras/vencimento da guia);
    2. As linhas locais (LancamentoWinthor) guardam ``nota_id`` (inclusive da
       nota não-âncora);
    3. ``_guia_necessita_lancamento``: guia multi com lançamento PARCIAL (1 de
       N notas) ainda precisa de lançamento; com todas lançadas, não precisa.
    """

    def setUp(self):
        self.app = create_app()
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.n1 = _criar_nota(6001, 'MA', 3.33)   # abaixo do mínimo
        self.n2 = _criar_nota(6002, 'MA', 39.51)  # acima do mínimo
        db.session.commit()
        self.guia = GuiaGNRE(
            nota_id=self.n2.id, uf_favorecida='MA', codigo_receita='100102',
            valor_principal=42.84, valor_fecp=0.0, valor_total=42.84,
            data_vencimento=date(2026, 9, 1), status='EMITIDA',
            codigo_barras='7' * 44, linha_digitavel='L',
            qrcode_payload='Q', ambiente_integracao='producao', is_multi=True,
        )
        db.session.add(self.guia)
        db.session.flush()
        db.session.add(GuiaNotaVinculo(guia_id=self.guia.id, nota_id=self.n1.id))
        db.session.add(GuiaNotaVinculo(guia_id=self.guia.id, nota_id=self.n2.id))
        db.session.commit()

    def tearDown(self):
        db.session.rollback()
        ids = [self.n1.id, self.n2.id]
        for v in GuiaNotaVinculo.query.filter(
            GuiaNotaVinculo.nota_id.in_(ids)
        ).all():
            db.session.delete(v)
        LancamentoWinthor.query.filter(
            LancamentoWinthor.nota_id.in_(ids)
        ).delete(synchronize_session=False)
        GuiaGNRE.query.filter(
            GuiaGNRE.nota_id.in_(ids)
        ).delete(synchronize_session=False)
        for n in (self.n1, self.n2):
            db.session.delete(n)
        db.session.commit()
        self.ctx.pop()

    def test_inserir_lancamento_individual_por_nota(self):
        from unittest.mock import MagicMock
        from app.services.lancamento_winthor import LancamentoWinthorService

        servico = LancamentoWinthorService()

        # ---- Mocks (Oracle/fornecedor/parâmetros) ----
        binds_capturados = []
        cursor_fake = MagicMock()
        cursor_fake.execute.side_effect = lambda sql, binds: binds_capturados.append(binds)
        servico.connection = MagicMock()
        servico.connection.cursor.return_value = cursor_fake
        servico.verificar_lancamento_existente = MagicMock(return_value=(False, None))
        servico.get_proximo_lancamento = MagicMock(
            side_effect=lambda autorizar_escrita=False: 90000 + len(binds_capturados)
        )

        from app.models.configuracao import FornecedorUF, ParametroLancamento
        from types import SimpleNamespace
        FornecedorUF.get_fornecedor_por_uf = staticmethod(
            lambda uf: SimpleNamespace(
                codconta='100018', codfornec='123', fornecedor='SEFAZ MA - DIFAL',
                historico_padrao='',
            )
        )
        ParametroLancamento.get_parametros = staticmethod(
            lambda: SimpleNamespace(
                tiplanc='C', tipoparceiro='F', tipopagto='C', moeda='R',
                dvag='*', prest='N', provparcemp='N', agrupado='N',
            )
        )

        ultimo_recnum = servico.inserir_lancamento_difal(
            self.guia, autorizar_escrita=True
        )

        # 2 lançamentos (1 por nota), valores individuais
        self.assertEqual(len(binds_capturados), 2)
        numnotas = sorted(b['NUMNOTA'] for b in binds_capturados)
        self.assertEqual(numnotas, [6001, 6002])
        valores = {b['NUMNOTA']: float(b['VALOR']) for b in binds_capturados}
        self.assertEqual(valores[6001], 3.33)
        self.assertEqual(valores[6002], 39.51)
        # Mesmo código de barras da guia em ambos
        self.assertTrue(all(b['NUMCODBARRA'] == self.guia.codigo_barras for b in binds_capturados))
        # RECNUM sequenciais distintos
        recnums = {b['RECNUM'] for b in binds_capturados}
        self.assertEqual(len(recnums), 2)
        self.assertEqual(ultimo_recnum, 90001)

        # Linhas locais: 2, com nota_id (inclusive a não-âncora 6001)
        locais = LancamentoWinthor.query.filter_by(guia_id=self.guia.id).all()
        self.assertEqual(len(locais), 2)
        notas_locais = sorted(l.nota_id for l in locais)
        self.assertEqual(notas_locais, sorted([self.n1.id, self.n2.id]))
        valores_locais = {l.nota_id: float(l.valor) for l in locais}
        self.assertEqual(valores_locais[self.n1.id], 3.33)
        self.assertEqual(valores_locais[self.n2.id], 39.51)

    def test_guia_necessita_lancamento_parcial(self):
        from app.services.gnre_integracao_service import GNREIntegracaoService

        # Sem lançamento → precisa
        self.assertTrue(GNREIntegracaoService._guia_necessita_lancamento(self.guia))

        # Lançamento APENAS da âncora (6002) → ainda precisa (6001 sem lançamento)
        db.session.add(LancamentoWinthor(
            guia_id=self.guia.id, nota_id=self.n2.id, numlanc=95000,
            codfilial='1', valor=39.51, status='ABERTO', tipo='DIFAL',
        ))
        db.session.commit()
        self.assertTrue(GNREIntegracaoService._guia_necessita_lancamento(self.guia))

        # Lançamento das DUAS notas → não precisa mais
        db.session.add(LancamentoWinthor(
            guia_id=self.guia.id, nota_id=self.n1.id, numlanc=95001,
            codfilial='1', valor=3.33, status='ABERTO', tipo='DIFAL',
        ))
        db.session.commit()
        self.assertFalse(GNREIntegracaoService._guia_necessita_lancamento(self.guia))


class TestReconsultaLoteProcessando(unittest.TestCase):
    """Lote 401: status EM_PROCESSAMENTO + teto de tentativas (regra mantida).

    - Manual: 401 → guia EM_PROCESSAMENTO (recibo mantido), sem teto.
    - Automático: após o TETO de tentativas infrutíferas (gnre_reconsulta_max_
      tentativas), a guia é CANCELADA e uma NOVA é gerada — regra estabelecida
      para excesso de reconsultas sem retorno (ex.: erro do portal GNRE).
    """

    def setUp(self):
        self.app = create_app()
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.n1 = _criar_nota(7001, 'MA', 6.00)
        db.session.commit()
        self.guia = GuiaGNRE(
            nota_id=self.n1.id, uf_favorecida='MA', codigo_receita='100102',
            valor_principal=6.0, valor_fecp=0.0, valor_total=6.0,
            data_vencimento=date(2026, 9, 1), status='ERRO',
            recibo_lote='26009999999999', ambiente_integracao='producao',
            tentativas_envio=3,
            situacao_lote_codigo='401',
            situacao_lote_descricao='Lote em Processamento',
        )
        db.session.add(self.guia)
        db.session.commit()

    def tearDown(self):
        db.session.rollback()
        # Remove também a guia regenerada (se criada) e vínculos/lançamentos
        for g in GuiaGNRE.query.filter(
            GuiaGNRE.nota_id == self.n1.id
        ).all():
            for v in GuiaNotaVinculo.query.filter_by(guia_id=g.id).all():
                db.session.delete(v)
            db.session.delete(g)
        db.session.delete(self.n1)
        db.session.commit()
        self.ctx.pop()

    def _mock_consulta_401(self, integracao):
        from unittest.mock import MagicMock
        integracao.gnre_service.consultar_resultado_lote = MagicMock(
            return_value={
                'situacao': '401',
                'descricao': 'Lote em Processamento',
                'numero_recibo': self.guia.recibo_lote,
                'data_hora_recibo': None,
                'guias': [],
            }
        )

    def test_manual_401_vira_em_processamento(self):
        from app.services.gnre_integracao_service import GNREIntegracaoService

        integracao = GNREIntegracaoService()
        self._mock_consulta_401(integracao)

        resultado = integracao.reconsultar_recibo(self.guia.id, origem='manual')
        db.session.refresh(self.guia)

        # Modo manual: sem teto — 401 mantém EM_PROCESSAMENTO com recibo
        self.assertEqual(resultado.get('status'), 'EM_PROCESSAMENTO')
        self.assertEqual(self.guia.status, 'EM_PROCESSAMENTO')
        self.assertEqual(self.guia.recibo_lote, '26009999999999')

    def test_automatico_teto_cancela_e_regenera(self):
        from unittest.mock import MagicMock
        import app.services.gnre_integracao_service as gis
        from app.services.gnre_integracao_service import GNREIntegracaoService

        # Teto = 2 (abaixo das 3 tentativas atuais) — regra estabelecida:
        # excesso de reconsultas infrutíferas → cancelar e regenerar.
        integracao = GNREIntegracaoService()
        self._mock_consulta_401(integracao)
        integracao.gnre_service.emitir_gnre_individual = MagicMock(
            return_value={'sucesso': False, 'erro': 'mock'}
        )
        # Força o teto baixo (patch no módulo — o serviço importa get_int por nome)
        original = gis.get_int
        gis.get_int = lambda chave, default=0: (
            2 if chave == 'gnre_reconsulta_max_tentativas' else original(chave, default)
        )
        try:
            resultado = integracao.reconsultar_recibo(self.guia.id, origem='automatica')
        finally:
            gis.get_int = original

        db.session.refresh(self.guia)
        # Teto atingido → CANCELADA (recibo mantido p/ auditoria) e nova guia
        self.assertEqual(self.guia.status, 'CANCELADA')
        self.assertIn('Esgotadas 2 reconsultas', self.guia.mensagem_erro or '')
        nova = GuiaGNRE.query.filter(
            GuiaGNRE.nota_id == self.n1.id,
            GuiaGNRE.status != 'CANCELADA',
        ).first()
        self.assertIsNotNone(nova, 'deve ter gerado uma nova guia para a nota')


class TestNotaNaoAncoraLiberadaAposCancelamento(unittest.TestCase):
    """Guia consolidada CANCELADA libera a nota não-âncora na UI (25/08/2026).

    Produção: interrupção no meio da reintegração de 2379+2409 → guia multi
    cancelada; a não-âncora (2379) ficava presa (badge "Consolidada na nota
    NNNN" sem botão Integrar/Cancelar). Agora a guia cancelada é excluída do
    vínculo na UI: a nota volta a ser integrável.
    """

    def setUp(self):
        self.app = create_app()
        self.app.config['WTF_CSRF_ENABLED'] = False
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.n_abaixo = _criar_nota(8101, 'MA', 3.33)
        self.n_ancora = _criar_nota(8102, 'MA', 39.51)
        db.session.commit()
        self.guia = GuiaGNRE(
            nota_id=self.n_ancora.id, uf_favorecida='MA', codigo_receita='100102',
            valor_principal=42.84, valor_fecp=0.0, valor_total=42.84,
            data_vencimento=date(2026, 9, 1), status='EMITIDA',
            codigo_barras='5' * 44, linha_digitavel='L', qrcode_payload='Q',
            ambiente_integracao='producao', is_multi=True,
        )
        db.session.add(self.guia)
        db.session.flush()
        db.session.add(GuiaNotaVinculo(guia_id=self.guia.id, nota_id=self.n_abaixo.id))
        db.session.add(GuiaNotaVinculo(guia_id=self.guia.id, nota_id=self.n_ancora.id))
        db.session.commit()

    def tearDown(self):
        db.session.rollback()
        for v in GuiaNotaVinculo.query.filter_by(guia_id=self.guia.id).all():
            db.session.delete(v)
        db.session.delete(self.guia)
        for n in (self.n_abaixo, self.n_ancora):
            db.session.delete(n)
        db.session.commit()
        self.ctx.pop()

    def _render_busca(self, numnota):
        c = self.app.test_client()
        with c.session_transaction() as sess:
            sess['usuario'] = {'usuariodb': 'T', 'matricula': '1', 'nome': 'T'}
        r = c.get(f'/notas/?busca={numnota}')
        self.assertEqual(r.status_code, 200)
        return r.data.decode('utf-8', 'ignore')

    def test_cancelar_libera_nao_ancora(self):
        # 1) Guia ATIVA: não-âncora consolidada, sem botão Integrar
        html = self._render_busca(8101)
        self.assertIn('Consolidada na nota 8102', html)
        self.assertNotIn('integrar-json', html)

        # 2) Cancela a guia consolidada
        self.guia.status = 'CANCELADA'
        self.guia.codigo_barras = None
        db.session.commit()

        # 3) Não-âncora liberada: badge sumiu + botão Integrar aparece
        from app.routes.notas import _situacao_gnre
        self.assertEqual(_situacao_gnre(self.n_abaixo), 'SEM_GUIA')

        html = self._render_busca(8101)
        self.assertNotIn('Consolidada na nota 8102', html)
        self.assertNotIn('Consolidada (2 notas)', html)
        self.assertIn('integrar-json', html)


if __name__ == '__main__':
    unittest.main(verbosity=2)
