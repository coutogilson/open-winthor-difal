"""Testes da importação manual de guia emitida fora do webservice (PDF/TXT).

Contexto (07/11/2026, NF 3424/RR): o portal processou a guia
(protocolo 26000553918119) mas o lote devolvido ao webservice fechou em
``situacaoGuia=3`` / motivo 703 ("Falha na validação do retorno da UF"). O XML
enviado era idêntico ao aprovado. A saída é registrar o PDF/TXT da guia no
WinGNRE, sem depender do webservice.

O importador não confia no arquivo: extrai o código de barras (44) e a linha
digitável (48) e confere valor, UF, chave da NF-e e nº de controle.

Execução:
    python -m unittest tests.test_importacao_guia -v
"""
import io
import os
import pathlib
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.config import Config  # noqa: E402

from app.services import importacao_guia as ig  # noqa: E402

CHAVE_NFE = '31261112345678000209550030000034241926851110'
CONTROLE = '0000000025854639'


def _codigo_barras(centavos='001234', controle='25854639', prefixo='8580'):
    """Código de 44 dígitos no layout real do GNRE (prefixo 858 + valor em
    ``codigo[9:15]``). O 4º dígito varia de guia para guia (8580..8589)."""
    codigo = prefixo + '00000' + centavos + '030622612010000000002' + controle
    assert len(codigo) == 44, len(codigo)
    return codigo


def _linha_digitavel(codigo):
    """48 dígitos: 4 blocos de 11 + DV módulo 11 (como o PDF do portal traz)."""
    blocos = [codigo[0:11], codigo[11:22], codigo[22:33], codigo[33:44]]
    return ''.join(
        bloco + str(ig.dv_modulo11(bloco)) for bloco in blocos
    )


CODIGO = _codigo_barras()                       # R$ 12,34
LINHA = _linha_digitavel(CODIGO)
BLOCO1, BLOCO2, BLOCO3, BLOCO4 = (
    CODIGO[0:11], CODIGO[11:22], CODIGO[22:33], CODIGO[33:44]
)

TEXTO_PDF = f"""
Guia Nacional de Recolhimento de Tributos Estaduais - GNRE
RR 100102
{CONTROLE}
08/11/2026
3424
11/2026
R$ 12,34
R$ 0,00
R$ 12,34
{BLOCO1} {LINHA[11]}  {BLOCO2} {LINHA[23]}  {BLOCO3} {LINHA[35]}  {BLOCO4} {LINHA[47]}
Nfe {CHAVE_NFE}.
"""

TEXTO_TXT = (
    '0212345678000209260005539181190\n'
    '100010RR10010220012345678000209EMPRESA EXEMPLO DE COMERCIO E SERVICOS '
    f'3424 NFE {CHAVE_NFE} '
    f'{CODIGO}{LINHA}3424225610\n'
)

# --- Guia REAL emitida no Portal GNRE (GNRE Simples) ---------------------
# NF 4029 / PE / receita 100102, emitida em 02/12/2026 após o webservice
# recusar com o erro 326 ("esta receita exige o minimo de 5 itens ... gerar a
# GNRE SIMPLES atraves do Portal GNRE"). O código começa em 8583 — o importador
# exigia 8585 e recusava o arquivo. Texto conforme o pypdf extrai do PDF
# (o CPF do destinatário foi mascarado).
CODIGO_PE = '85830000016671703062633601012600029917193600'
LINHA_PE = '858300000165671703062635360101260000299171936002'
VALOR_PE = 1667.17

TEXTO_PDF_PE = f"""
Total a Recolher
UF Favorecida
Nº de Controle
Data de Vencimento
Nº Documento de Origem
Período de Referência ParcelaDados do Destinatário
PE 100102
0126000299171936
02/12/2026
000004029
12/2026
R$ 1.667,17
R$ 0,00
R$ 0,00
R$ 0,00
R$ 1.667,17
85830000016 5  67170306263 5  36010126000 0  29917193600 2
CPF/CNPJ/Insc. Est.: 000.000.000-00
RECIFE
Chave da NFe: 31261212345678000209550030000040291391297612
1ª via - Banco
EMPRESA EXEMPLO DE COMERCIO E SERVICOS  12.345.678/0002-09
Município:
CEP: 01000-000
CIDADE EXEMPLO
UF: MG
Guia Nacional de Recolhimento de Tributos Estaduais - GNRE
Código da Receita
Reservado à Fiscalização
2ª via - Contribuinte
85830000016 5  67170306263 5  36010126000 0  29917193600 2
PE
"""


def _nota(numnota=3424, chave=CHAVE_NFE):
    return SimpleNamespace(numnota=numnota, chave_nfe=chave)


def _guia(valor=12.34, status='ERRO', codigo_barras=None, nota=None, guia_id=2256):
    return SimpleNamespace(
        id=guia_id,
        uf_favorecida='RR',
        valor_total=valor,
        status=status,
        codigo_barras=codigo_barras,
        linha_digitavel=None,
        data_vencimento=None,
        data_emissao=None,
        mensagem_erro='Falha na comunicação com a UF (protocolo 26000553911330).',
        arquivo_pdf=None,
        exige_emissao_manual=False,
        nota=nota if nota is not None else _nota(),
    )


def _guia_pe():
    """Guia 3067 da produção: NF 4029/PE, receita 100102, R$ 1.667,17."""
    return SimpleNamespace(
        id=3067,
        uf_favorecida='PE',
        codigo_receita='100102',
        valor_total=VALOR_PE,
        status='ERRO',
        codigo_barras=None,
        linha_digitavel=None,
        data_vencimento=None,
        data_emissao=None,
        mensagem_erro=(
            'Guia não processada:\nCódigo: 326 | Campo: tipoGnre | Descrição: '
            'Esta receita exige o minimo de 5 itens de pagamento na emissao '
            'via webservice.'
        ),
        arquivo_pdf=None,
        exige_emissao_manual=True,
        nota=SimpleNamespace(
            numnota=4029,
            chave_nfe='31261212345678000209550030000040291391297612',
        ),
    )


class TestLocalizarCodigoBarras(unittest.TestCase):
    """Extração do código de barras/linha digitável nos dois formatos."""

    def test_pdf_com_linha_digitavel(self):
        codigo, linha = ig.localizar_codigo_barras(TEXTO_PDF, valor=12.34, numero_controle=CONTROLE)
        self.assertEqual(codigo, CODIGO)
        self.assertEqual(linha, LINHA)
        self.assertEqual(ig._reduzir_linha(linha), codigo)

    def test_txt_do_lote(self):
        codigo, linha = ig.localizar_codigo_barras(TEXTO_TXT, valor=12.34)
        self.assertEqual(codigo, CODIGO)
        self.assertEqual(linha, LINHA)

    def test_nao_confunde_com_a_chave_da_nfe(self):
        """A chave da NF-e também tem 44 dígitos — não pode virar código de barras."""
        with self.assertRaises(ig.ImportacaoInvalida):
            ig.localizar_codigo_barras(f'Nfe {CHAVE_NFE}', valor=12.34)

    def test_recusa_documento_sem_codigo(self):
        with self.assertRaises(ig.ImportacaoInvalida):
            ig.localizar_codigo_barras('apenas um texto sem números', valor=12.34)

    def test_texto_vazio(self):
        with self.assertRaises(ig.ImportacaoInvalida):
            ig.texto_do_arquivo('x.txt', b'')


class TestConferirDocumento(unittest.TestCase):
    """O documento tem de ser o desta guia."""

    def test_documento_correto(self):
        problemas = ig.conferir_documento(_guia(), TEXTO_PDF, CODIGO, LINHA)
        self.assertEqual(problemas, [])

    def test_valor_divergente(self):
        problemas = ig.conferir_documento(_guia(valor=99.99), TEXTO_PDF, CODIGO, LINHA)
        self.assertTrue(any('valor' in p for p in problemas), problemas)

    def test_chave_de_outra_nota(self):
        nota = _nota(chave='31261112345678000209550030000034241926851111')
        problemas = ig.conferir_documento(_guia(nota=nota), TEXTO_PDF, CODIGO, LINHA)
        self.assertTrue(any('chave' in p for p in problemas), problemas)

    def test_uf_ausente(self):
        guia = _guia()
        guia.uf_favorecida = 'BA'
        problemas = ig.conferir_documento(guia, TEXTO_PDF, CODIGO, LINHA)
        self.assertTrue(any('UF' in p for p in problemas), problemas)

    def test_pdf_sem_pypdf_devolve_erro_claro(self):
        """Servidor sem pypdf: recusa com mensagem útil (o TXT continua valendo)."""
        import sys
        from unittest.mock import patch

        with patch.dict(sys.modules, {'pypdf': None}):
            with self.assertRaises(ig.ImportacaoInvalida) as contexto:
                ig.texto_do_arquivo('guia.pdf', b'%PDF-1.4\nconteudo')
        self.assertIn('pypdf', str(contexto.exception))
        self.assertIn('TXT', str(contexto.exception))


class TestRegistrarGuiaImportada(unittest.TestCase):
    """Registro em si: grava código, vencimento, status e guarda o original."""

    def test_registra_pdf(self):
        guia = _guia()
        dados = ig.registrar_guia_importada(guia, 'GNRE_Lote_26000553918119.pdf',
                                            TEXTO_PDF.encode('utf-8'))
        self.assertEqual(guia.status, 'EMITIDA')
        self.assertEqual(guia.codigo_barras, CODIGO)
        self.assertEqual(guia.linha_digitavel, LINHA)
        self.assertIsNone(guia.mensagem_erro)
        self.assertEqual(str(guia.data_vencimento), '2026-11-08')
        self.assertEqual(dados['codigo_barras'], CODIGO)
        # O documento original fica guardado na própria guia
        self.assertEqual(guia.arquivo_pdf, TEXTO_PDF.encode('utf-8'))
        self.assertEqual(dados['arquivo_tamanho'], len(TEXTO_PDF.encode('utf-8')))

    def test_guia_ja_emitida_e_recusada(self):
        guia = _guia(status='EMITIDA')
        with self.assertRaises(ig.ImportacaoInvalida):
            ig.registrar_guia_importada(guia, 'guia.txt', TEXTO_TXT.encode('utf-8'))

    def test_guia_com_codigo_de_barras_e_recusada(self):
        guia = _guia(codigo_barras='85850000000123456789011301000000002585463900')
        with self.assertRaises(ig.ImportacaoInvalida):
            ig.registrar_guia_importada(guia, 'guia.txt', TEXTO_TXT.encode('utf-8'))

    def test_valor_divergente_nao_grava_nada(self):
        guia = _guia(valor=99.99)
        with self.assertRaises(ig.ImportacaoInvalida):
            ig.registrar_guia_importada(guia, 'guia.txt', TEXTO_PDF.encode('utf-8'))
        self.assertIsNone(guia.codigo_barras)
        self.assertEqual(guia.status, 'ERRO')


class TestRotaImportarGuia(unittest.TestCase):
    """POST /guias/<id>/importar-guia ponta a ponta (test client)."""

    @classmethod
    def setUpClass(cls):
        cls._uri_original = Config.SQLALCHEMY_DATABASE_URI
        base = pathlib.Path('temp')
        base.mkdir(exist_ok=True)
        banco = (base / 'test_importacao_guia.db').resolve()
        if banco.exists():
            banco.unlink()
        Config.SQLALCHEMY_DATABASE_URI = f'sqlite:///{banco.as_posix()}'

        from app import create_app, db
        cls.db = db
        cls.app = create_app()
        cls.app.config['WTF_CSRF_ENABLED'] = False
        cls.ctx = cls.app.app_context()
        cls.ctx.push()
        db.create_all()

        from app.models.guia_gnre import GuiaGNRE
        from app.models.nota_fiscal import NotaFiscal

        nota = NotaFiscal(
            codfilial='2', numtransvenda=903424, numnota=3424,
            data_emissao=None, valor_total=353.08, cliente='CLIENTE TESTE',
            uf_destino='RR', status='ATIVA', tem_difal=True,
            valor_difal_total=12.34, valor_fcp_total=0.0, chave_nfe=CHAVE_NFE,
            cnpj_cliente='44718322200', ie_cliente='ISENTO', tipo_pessoa_fj='F',
            codibge_destino='1400100', cgc_filial='12345678000209',
        )
        db.session.add(nota)
        db.session.commit()

        cls.guia = GuiaGNRE(
            nota_id=nota.id, uf_favorecida='RR', codigo_receita='100102',
            valor_principal=12.34, valor_total=12.34, status='ERRO',
            ambiente_integracao='producao', tentativas_envio=1,
            mensagem_erro='Falha na comunicação com a UF (protocolo 26000553911330).',
        )
        db.session.add(cls.guia)
        db.session.commit()

        cls.client = cls.app.test_client()
        with cls.client.session_transaction() as sessao:
            sessao['usuario'] = 'teste'

    @classmethod
    def tearDownClass(cls):
        cls.db.session.remove()
        cls.db.drop_all()
        cls.ctx.pop()
        Config.SQLALCHEMY_DATABASE_URI = cls._uri_original

    def test_importa_txt(self):
        resposta = self.client.post(
            f'/guias/{self.guia.id}/importar-guia',
            data={'arquivo': (io.BytesIO(TEXTO_TXT.encode('utf-8')), '26000553918119.txt')},
            content_type='multipart/form-data',
        )
        self.assertEqual(resposta.status_code, 200, resposta.get_data(as_text=True))
        corpo = resposta.get_json()
        self.assertTrue(corpo['sucesso'], corpo)
        self.assertEqual(corpo['dados']['codigo_barras'], CODIGO)

        self.db.session.expire_all()
        from app.models.guia_gnre import GuiaGNRE
        guia = self.db.session.get(GuiaGNRE, self.guia.id)
        self.assertEqual(guia.status, 'EMITIDA')
        self.assertEqual(guia.codigo_barras, CODIGO)
        self.assertIsNone(guia.mensagem_erro)

    def test_arquivo_de_outra_nota_e_recusado(self):
        from app.models.guia_gnre import GuiaGNRE
        from app.models.nota_fiscal import NotaFiscal

        nota2 = NotaFiscal(
            codfilial='2', numtransvenda=903500, numnota=3500, valor_total=100.0,
            cliente='OUTRO', uf_destino='RR', status='ATIVA', tem_difal=True,
            valor_difal_total=12.34, valor_fcp_total=0.0,
            # chave de OUTRA nota: o arquivo importado é da 3424
            chave_nfe='31261112345678000209550030000034241926851111',
        )
        self.db.session.add(nota2)
        self.db.session.commit()
        guia2 = GuiaGNRE(
            nota_id=nota2.id, uf_favorecida='RR', codigo_receita='100102',
            valor_principal=12.34, valor_total=12.34, status='ERRO',
        )
        self.db.session.add(guia2)
        self.db.session.commit()

        # O texto é da nota 3424; a guia é de outra nota → recusa
        resposta = self.client.post(
            f'/guias/{guia2.id}/importar-guia',
            data={'arquivo': (io.BytesIO(TEXTO_TXT.encode('utf-8')), 'lote.txt')},
            content_type='multipart/form-data',
        )
        self.assertEqual(resposta.status_code, 400, resposta.get_data(as_text=True))
        self.assertFalse(resposta.get_json()['sucesso'])

    def test_sem_arquivo(self):
        resposta = self.client.post(
            f'/guias/{self.guia.id}/importar-guia',
            data={}, content_type='multipart/form-data',
        )
        self.assertEqual(resposta.status_code, 400)


class TestInterfaceImportacao(unittest.TestCase):
    """A tela /notas oferece a importação em dois pontos (recibo e "Ver erro")."""

    TEMPLATE = pathlib.Path('app/templates/notas/listar.html').read_text(encoding='utf-8')

    def test_modal_de_recibo_tem_o_bloco_de_importacao(self):
        self.assertIn('arquivo-importar-guia', self.TEMPLATE)
        self.assertIn('window.importarGuiaModal', self.TEMPLATE)
        self.assertIn('guias.importar_guia', self.TEMPLATE)

    def test_bloco_condicionado_a_guia_sem_codigo_de_barras(self):
        self.assertIn('if (!d.codigo_barras)', self.TEMPLATE)
        self.assertIn('if (!g.codigo_barras)', self.TEMPLATE)

    def test_modal_ver_erro_tambem_permite_importar(self):
        """09/11/2026: no modal 'Ver erro' a opção não existia e não era achada."""
        self.assertIn('arquivo-erro-', self.TEMPLATE)
        self.assertIn('window.importarGuiaErro', self.TEMPLATE)
        self.assertIn('importar-erro-resultado-', self.TEMPLATE)

    def test_envia_csrf_no_ajax(self):
        self.assertIn("headers: token ? {'X-CSRFToken': token.value} : {}", self.TEMPLATE)


class TestGuiaEmitidaNoPortal(unittest.TestCase):
    """Caso real (02/12/2026, NF 4029/PE): guia tirada no Portal GNRE como
    "GNRE Simples" porque o webservice recusou com o erro 326. O importador
    antigo exigia código começando em 8585 e recusava este documento
    (o código real começa em 8583)."""

    def test_le_codigo_do_portal_que_comeca_em_8583(self):
        codigo, linha = ig.localizar_codigo_barras(
            TEXTO_PDF_PE, valor=VALOR_PE, numero_controle='0126000299171936'
        )
        self.assertEqual(codigo, CODIGO_PE)
        self.assertEqual(linha, LINHA_PE)
        self.assertTrue(ig.linha_digitavel_valida(linha))
        self.assertEqual(ig._reduzir_linha(linha), CODIGO_PE)

    def test_o_quarto_digito_do_codigo_nao_e_fixo(self):
        """8580..8589: os 960 códigos do banco de produção têm TODOS os valores.

        Antes o leitor só aceitava 8585 (e o fallback também), então qualquer
        guia com outro 4º dígito era recusada.
        """
        for quarto in range(10):
            codigo = _codigo_barras(prefixo=f'858{quarto}')
            linha = _linha_digitavel(codigo)
            texto = (
                f'Guia Nacional de Recolhimento de Tributos Estaduais - GNRE\n'
                f'R$ 12,34\n'
                f'{codigo[0:11]} {linha[11]}  {codigo[11:22]} {linha[23]}  '
                f'{codigo[22:33]} {linha[35]}  {codigo[33:44]} {linha[47]}\n'
            )
            achado, linha_lida = ig.localizar_codigo_barras(texto, valor=12.34)
            self.assertEqual(achado, codigo, f'prefixo 858{quarto}')
            self.assertEqual(linha_lida, linha)

    def test_valor_da_guia_fica_em_codigo_9_15(self):
        """Campo do valor no código real: 6 dígitos (R$ 1.667,17 → 166717)."""
        self.assertEqual(CODIGO_PE[ig.POSICAO_CENTAVOS], '166717')
        self.assertEqual(ig._centavos(VALOR_PE), '166717')
        # O antigo comparava 4 dígitos em outra posição — nunca casa acima de
        # R$ 99,99 e só passava por acidente nos testes com valor pequeno.
        self.assertNotEqual(ig._centavos(VALOR_PE), '1667')

    def test_documento_do_portal_confere_com_a_guia(self):
        problemas = ig.conferir_documento(_guia_pe(), TEXTO_PDF_PE, CODIGO_PE, LINHA_PE)
        self.assertEqual(problemas, [])

    def test_registrar_guia_do_portal_resolve_a_emissao_manual(self):
        guia = _guia_pe()
        dados = ig.registrar_guia_importada(
            guia, '4029.pdf', TEXTO_PDF_PE.encode('utf-8')
        )
        self.assertEqual(guia.status, 'EMITIDA')
        self.assertEqual(guia.codigo_barras, CODIGO_PE)
        self.assertEqual(guia.linha_digitavel, LINHA_PE)
        # A marca que tirava a guia da reconsulta automática não faz mais sentido
        self.assertFalse(guia.exige_emissao_manual)
        self.assertIsNone(guia.mensagem_erro)
        self.assertEqual(dados['numero_controle'], '0126000299171936')
        self.assertEqual(str(guia.data_vencimento), '2026-12-02')


if __name__ == '__main__':
    unittest.main(verbosity=2)
