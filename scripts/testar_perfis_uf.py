"""Testa geração de XML GNRE com perfis por UF (Manual v2.15).

Valida: tipo/valor do documentoOrigem por UF, referencia, destinatario,
detalhamentoReceita e camposExtras oficiais (produção).

Uso::
    python scripts/testar_perfis_uf.py
    python scripts/testar_perfis_uf.py --uf RJ PR MT MS RS SE
"""
import argparse
import datetime
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app
from app.models.nota_fiscal import NotaFiscal
from app.models.guia_gnre import GuiaGNRE
from app.services.gnre_service import GNREService

app = create_app()

CHAVE = '35260812345678000110550010000020221345678944'


def criar_nota(uf):
    n = NotaFiscal()
    n.id = 9999; n.codfilial = '1'; n.numnota = 2022
    n.data_emissao = datetime.date(2026, 8, 5); n.data_saida = datetime.date(2026, 8, 5)
    n.especie = 'NF'; n.valor_total = 1000.00; n.cliente = 'CLIENTE TESTE LTDA'
    n.uf_destino = uf; n.cnpj_cliente = '12345678000199'; n.ie_cliente = '1234567890'
    n.tipo_pessoa_fj = 'J'; n.codibge_destino = '3304557'; n.municipio_destino = 'TESTE'
    n.cgc_filial = '12345678000110'; n.chave_nfe = CHAVE; n.chave_cte = ''
    n.valor_difal_total = 100.00; n.valor_fcp_total = 0.00; n.tem_difal = True
    return n


def criar_guia(uf):
    g = GuiaGNRE()
    g.id = 1; g.uf_favorecida = uf; g.codigo_receita = '100102'
    g.valor_principal = 100.00; g.valor_fecp = 0.00; g.valor_total = 100.00
    g.data_vencimento = datetime.date(2026, 8, 25); g.numero_controle = '1234567890'
    return g


def extrair(xml, tag):
    m = re.search(rf'<{tag}[^>]*>(.*?)</{tag}>', xml, re.DOTALL)
    return m.group(1) if m else None


def extrair_tipo_doc(xml):
    """Extrai o atributo tipo do <documentoOrigem tipo="..">."""
    m = re.search(r'<documentoOrigem tipo="(\d+)"', xml)
    return m.group(1) if m else None


def testar_uf(gnre, uf, exp):
    guia = criar_guia(uf); guia.nota = criar_nota(uf)
    xml = gnre.gerar_xml_lote([guia]).decode('utf-8')
    erros = []

    doc = extrair(xml, 'documentoOrigem')
    tipo_atual = extrair_tipo_doc(xml)
    if exp.get('tipo_doc'):
        if not doc:
            erros.append(f'docOrigem nao enviado (esperado tipo {exp["tipo_doc"]})')
        elif tipo_atual != exp['tipo_doc']:
            erros.append(f'tipo {tipo_atual} != esperado {exp["tipo_doc"]}')
        if exp.get('valor_doc') and doc:
            val = doc.strip()
            if val != exp['valor_doc']:
                erros.append(f'valor docOrigem {val} != {exp["valor_doc"]}')
    elif doc:
        erros.append(f'docOrigem enviado ({doc}) mas perfil diz NAO')

    tem_ref = '<referencia>' in xml
    if exp.get('referencia') is False and tem_ref:
        erros.append('referencia enviada mas perfil diz NAO')
    if exp.get('referencia') is True and not tem_ref:
        erros.append('referencia NAO enviada mas perfil diz SIM')

    tem_dest = '<contribuinteDestinatario>' in xml
    if exp.get('destinatario') is False and tem_dest:
        erros.append('destinatario enviado mas perfil diz NAO')
    if exp.get('destinatario') is True and not tem_dest:
        erros.append('destinatario NAO enviado mas perfil diz SIM')

    det = extrair(xml, 'detalhamentoReceita')
    if exp.get('detalhamento'):
        if det != exp['detalhamento']:
            erros.append(f'detalhamento {det} != {exp["detalhamento"]}')
    elif det:
        erros.append(f'detalhamento enviado ({det}) mas perfil diz NAO')

    campos = re.findall(r'<codigo>(\d+)</codigo>', extrair(xml, 'camposExtras') or '')
    if sorted(campos) != sorted(exp.get('campos', [])):
        erros.append(f'camposExtras {campos} != esperados {exp.get("campos", [])}')

    status = 'OK' if not erros else 'FALHOU'
    print(f'\n[{status}] {uf}')
    print(f'  docOrigem: {doc or "(omitido)"}')
    print(f'  referencia: {"SIM" if tem_ref else "NAO"} | dest: {"SIM" if tem_dest else "NAO"}')
    print(f'  detalhamento: {det or "(nenhum)"} | campos: {campos}')
    for e in erros:
        print(f'    - ERRO: {e}')
    return not erros


EXPECTATIVAS = {
    'RJ': {'tipo_doc': '24', 'valor_doc': CHAVE, 'referencia': False,
           'destinatario': True, 'detalhamento': None, 'campos': ['117']},
    'PR': {'tipo_doc': '10', 'valor_doc': '2022', 'referencia': False,
           'destinatario': True, 'detalhamento': None, 'campos': ['107']},
    'MT': {'tipo_doc': '22', 'valor_doc': CHAVE, 'referencia': True,
           'destinatario': False, 'detalhamento': '000055', 'campos': []},
    'MS': {'tipo_doc': None, 'valor_doc': None, 'referencia': False,
           'destinatario': True, 'detalhamento': None, 'campos': ['88']},
    # RS aceita 22 (CHAVE NFe), 23 (CHAVE CTe) e 24 (CHAVE DFe).
    # Para operação NFe, o tipo preferencial é 22 (CHAVE DA NFe).
    'RS': {'tipo_doc': '22', 'valor_doc': CHAVE, 'referencia': False,
           'destinatario': True, 'detalhamento': None, 'campos': ['74']},
    'SE': {'tipo_doc': '10', 'valor_doc': '2022', 'referencia': True,
           'destinatario': True, 'detalhamento': None, 'campos': ['77']},
    # BA/100102 (produção v2.15, consulta 11/08/2026): aceita 22 (CHAVE NFe)
    # e 23 (CHAVE CTe); exige referencia; NÃO usa destinatário nem campos extras.
    'BA': {'tipo_doc': '22', 'valor_doc': CHAVE, 'referencia': True,
           'destinatario': False, 'detalhamento': None, 'campos': []},
}


def main():
    parser = argparse.ArgumentParser(description='Valida geração XML com perfis')
    parser.add_argument('--uf', nargs='+', default=[])
    args = parser.parse_args()
    ufs = [u.upper() for u in args.uf] or list(EXPECTATIVAS.keys())
    with app.app_context():
        gnre = GNREService(ambiente='producao')
        ok = sum(1 for uf in ufs if testar_uf(gnre, uf, EXPECTATIVAS[uf]))
        print(f'\n{ok}/{len(ufs)} UFs passaram na validação')


if __name__ == '__main__':
    main()