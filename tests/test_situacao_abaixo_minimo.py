"""Regra de negócio: ABAIXO_MINIMO em NOTAS = apenas notas aguardando consolidação.

Caso real (16/09/2026): a nota 2571 (MA, R$ 9,26) tinha uma reserva
ABAIXO_MINIMO órfã (guia 609) E uma guia consolidada PAGA (guia 768). O badge
já mostrava PAGA (prioridade), mas o filtro ``/notas?status_gnre=ABAIXO_MINIMO``
e o card "Notas aguardando consolidação" contavam a nota como abaixo do
mínimo, porque olhavam apenas "existe alguma guia com esse status".

Valida:
1. Badge (``situacao_gnre``): reserva só vale enquanto nenhuma guia
   consolidada ativa (tipoGnre=1) cobrir a nota e nenhuma guia própria
   PAGA/EMITIDA/PENDENTE vencer na prioridade;
2. Filtro/contador (``subquery_notas_aguardando_consolidacao``) devolvem
   exatamente as notas cujo badge é ABAIXO_MINIMO;
3. ``liberar_reservas_abaixo_minimo_obsoletas`` remove a reserva órfã
   (dry_run apenas lista) e preserva a reserva legítima.

Execução:
    python -m unittest tests.test_situacao_abaixo_minimo -v
"""
import os
import sys
import unittest
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app, db  # noqa: E402
from app.models.nota_fiscal import NotaFiscal  # noqa: E402
from app.models.guia_gnre import GuiaGNRE, GuiaNotaVinculo  # noqa: E402
from app.services.situacao_gnre import (  # noqa: E402
    situacao_gnre,
    subquery_notas_aguardando_consolidacao,
    nota_aguarda_consolidacao,
    liberar_reservas_abaixo_minimo_obsoletas,
)


def _criar_nota(numnota, uf, valor_difal):
    nota = NotaFiscal(
        codfilial='1',
        numtransvenda=70000 + numnota,
        numnota=numnota,
        data_emissao=date(2026, 9, 10),
        valor_total=1000.0,
        cliente='CLIENTE TESTE RESERVA',
        uf_destino=uf,
        # Chave distinta por nota (44 dígitos) — evita colisão entre testes
        chave_nfe=f'35260912345678000190550010000{numnota:05d}1234567890',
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
    db.session.flush()
    return nota


def _criar_reserva(nota, valor=3.33):
    guia = GuiaGNRE(
        nota_id=nota.id,
        uf_favorecida=nota.uf_destino,
        codigo_receita='100102',
        valor_principal=valor,
        valor_fecp=0.0,
        valor_total=valor,
        data_vencimento=date(2026, 9, 20),
        status='ABAIXO_MINIMO',
        ambiente_integracao='producao',
    )
    db.session.add(guia)
    return guia


def _criar_guia_multi(nota_ancora, notas, status='PAGA'):
    guia = GuiaGNRE(
        nota_id=nota_ancora.id,
        uf_favorecida=nota_ancora.uf_destino,
        codigo_receita='100102',
        valor_principal=42.84,
        valor_fecp=0.0,
        valor_total=42.84,
        data_vencimento=date(2026, 9, 20),
        status=status,
        ambiente_integracao='producao',
        is_multi=True,
        codigo_barras=f'9{guia_barcode_seed():0>43}'[:44] if status in ('PAGA', 'EMITIDA') else None,
    )
    db.session.add(guia)
    db.session.flush()
    for nota in notas:
        db.session.add(GuiaNotaVinculo(guia_id=guia.id, nota_id=nota.id))
    return guia


def guia_barcode_seed():
    """Sequência simples para gerar códigos de barras únicos entre testes."""
    guia_barcode_seed.atual += 1
    return guia_barcode_seed.atual


guia_barcode_seed.atual = 500000


class BaseReservas(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.notas = []
        self.guias = []

        # 9101 — reserva legítima (aguardando consolidação)
        self.n_reserva = _criar_nota(9101, 'MA', 3.33)
        self.guias.append(_criar_reserva(self.n_reserva))

        # 9102 — reserva órfã: já consolidada em guia multi PAGA
        self.n_consolidada = _criar_nota(9102, 'MA', 3.33)
        self.guias.append(_criar_reserva(self.n_consolidada))

        # 9103 — âncora da guia consolidada PAGA
        self.n_ancora = _criar_nota(9103, 'MA', 39.51)

        # 9104 — reserva órfã: já tem guia própria EMITIDA
        self.n_emitida = _criar_nota(9104, 'MA', 3.33)
        self.guias.append(_criar_reserva(self.n_emitida))
        guia_emitida = GuiaGNRE(
            nota_id=self.n_emitida.id, uf_favorecida='MA', codigo_receita='100102',
            valor_principal=3.33, valor_fecp=0.0, valor_total=3.33,
            data_vencimento=date(2026, 9, 20), status='EMITIDA',
            ambiente_integracao='producao',
            codigo_barras=f'8{guia_barcode_seed():0>43}'[:44],
        )
        db.session.add(guia_emitida)
        self.guias.append(guia_emitida)

        # 9105 — reserva órfã: já consolidada em guia multi EM ERRO (a
        # consolidação aconteceu, só o envio falhou — não é "aguardando")
        self.n_multi_erro = _criar_nota(9105, 'MA', 3.33)
        self.guias.append(_criar_reserva(self.n_multi_erro))
        self.n_ancora_erro = _criar_nota(9106, 'MA', 39.51)

        db.session.commit()
        self.notas = [self.n_reserva, self.n_consolidada, self.n_ancora,
                      self.n_emitida, self.n_multi_erro, self.n_ancora_erro]
        self.guias.append(_criar_guia_multi(
            self.n_ancora, [self.n_consolidada, self.n_ancora], status='PAGA'))
        self.guias.append(_criar_guia_multi(
            self.n_ancora_erro, [self.n_multi_erro, self.n_ancora_erro],
            status='ERRO'))
        db.session.commit()

    def tearDown(self):
        db.session.rollback()
        from app.models.lancamento import LancamentoWinthor
        ids = [n.id for n in self.notas if n.id]
        guia_ids = [g.id for g in self.guias if g.id]
        LancamentoWinthor.query.filter(
            LancamentoWinthor.guia_id.in_(guia_ids)
        ).delete(synchronize_session=False)
        GuiaNotaVinculo.query.filter(
            GuiaNotaVinculo.nota_id.in_(ids)
        ).delete(synchronize_session=False)
        GuiaNotaVinculo.query.filter(
            GuiaNotaVinculo.guia_id.in_(guia_ids)
        ).delete(synchronize_session=False)
        GuiaGNRE.query.filter(GuiaGNRE.nota_id.in_(ids)).delete(
            synchronize_session=False)
        for n in self.notas:
            if n.id:
                db.session.delete(n)
        db.session.commit()
        self.ctx.pop()

    def _ids_aguardando_consolidacao(self):
        """IDs do filtro restritos às notas DESTE teste (o banco é o real)."""
        ids_teste = {n.id for n in self.notas}
        return {
            row[0] for row in subquery_notas_aguardando_consolidacao().all()
        } & ids_teste


class TestSituacaoReservaAbaixoMinimo(BaseReservas):
    def test_badge_reserva_vigente(self):
        self.assertEqual(situacao_gnre(self.n_reserva), 'ABAIXO_MINIMO')
        self.assertTrue(nota_aguarda_consolidacao(self.n_reserva.id))

    def test_badge_ignora_reserva_quando_nota_consolidada(self):
        # Guia consolidada PAGA vence; a reserva órfã não define a situação
        self.assertEqual(situacao_gnre(self.n_consolidada), 'PAGA')
        self.assertFalse(nota_aguarda_consolidacao(self.n_consolidada.id))

    def test_badge_ignora_reserva_quando_guia_propria_emitida(self):
        self.assertEqual(situacao_gnre(self.n_emitida), 'EMITIDA')
        self.assertFalse(nota_aguarda_consolidacao(self.n_emitida.id))

    def test_badge_ignora_reserva_quando_consolidada_em_erro(self):
        # A consolidação já ocorreu (guia tipoGnre=1 ativa, ainda que ERRO):
        # a nota não está "aguardando consolidação"
        self.assertEqual(situacao_gnre(self.n_multi_erro), 'ERRO')
        self.assertFalse(nota_aguarda_consolidacao(self.n_multi_erro.id))

    def test_filtro_so_traz_reserva_vigente(self):
        self.assertEqual(self._ids_aguardando_consolidacao(), {self.n_reserva.id})

    def test_listagem_http_respeita_regra(self):
        c = self.app.test_client()
        with c.session_transaction() as sess:
            sess['usuario'] = {'usuariodb': 'T', 'matricula': '1', 'nome': 'T'}

        # Reserva vigente → aparece no filtro "Abaixo do mínimo"
        r = c.get('/notas/?status_gnre=ABAIXO_MINIMO&busca=9101')
        self.assertEqual(r.status_code, 200)
        # 24/10/2026: o nº da nota passou a viver num <span> dentro da célula
        # (lista compacta) — o contrato é "a nota 9101 aparece na listagem".
        self.assertIn('<span class="nota-num">9101</span>',
                      r.data.decode('utf-8', 'ignore'))

        # Consolidada/paga → NÃO aparece, apesar da reserva órfã no banco
        r = c.get('/notas/?status_gnre=ABAIXO_MINIMO&busca=9102')
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('<span class="nota-num">9102</span>',
                         r.data.decode('utf-8', 'ignore'))


class TestLiberarReservasObsoletas(BaseReservas):
    def _liberar(self, dry_run=False):
        """Restrito às notas do teste — NUNCA toca no restante do banco real."""
        return liberar_reservas_abaixo_minimo_obsoletas(
            dry_run=dry_run, nota_ids=[n.id for n in self.notas]
        )

    def test_dry_run_nao_altera(self):
        resumo = self._liberar(dry_run=True)
        guias = {r['guia_id'] for r in resumo}
        # Órfãs: reserva da consolidada (9102) e da multi em erro (9105)
        orfas = {
            g.id for g in self.guias
            if g.status == 'ABAIXO_MINIMO' and g.nota_id in
            (self.n_consolidada.id, self.n_multi_erro.id)
        }
        self.assertTrue(orfas.issubset(guias))
        # Reserva legítima (9101) e a de guia EMITIDA não podem entrar no dry
        # run como órfãs do conjunto reserva-vigente
        legitima = next(
            g for g in self.guias
            if g.status == 'ABAIXO_MINIMO' and g.nota_id == self.n_reserva.id
        )
        self.assertNotIn(legitima.id, guias)
        self.assertIsNotNone(db.session.get(GuiaGNRE, legitima.id))

    def test_remove_apenas_orfas(self):
        legitima = next(
            g for g in self.guias
            if g.status == 'ABAIXO_MINIMO' and g.nota_id == self.n_reserva.id
        )
        orfa = next(
            g for g in self.guias
            if g.status == 'ABAIXO_MINIMO' and g.nota_id == self.n_consolidada.id
        )

        self._liberar()

        self.assertIsNone(db.session.get(GuiaGNRE, orfa.id))
        self.assertIsNotNone(db.session.get(GuiaGNRE, legitima.id))
        self.assertEqual(self._ids_aguardando_consolidacao(), {self.n_reserva.id})

    def test_preserva_reserva_com_lancamento(self):
        """Reserva com lançamento PCLANC não é removida (defensivo)."""
        from app.models.lancamento import LancamentoWinthor

        orfa = next(
            g for g in self.guias
            if g.status == 'ABAIXO_MINIMO' and g.nota_id == self.n_consolidada.id
        )
        db.session.add(LancamentoWinthor(
            guia_id=orfa.id, nota_id=self.n_consolidada.id, numlanc=97001,
            codfilial='1', valor=3.33, status='ABERTO', tipo='DIFAL',
        ))
        db.session.commit()

        self._liberar()

        self.assertIsNotNone(db.session.get(GuiaGNRE, orfa.id))
        LancamentoWinthor.query.filter_by(guia_id=orfa.id).delete(
            synchronize_session=False)
        db.session.commit()


if __name__ == '__main__':
    unittest.main(verbosity=2)
