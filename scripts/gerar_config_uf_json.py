"""Gera perfis declarativos por (receita × UF) a partir dos resultados do SOAP.

Converte ``resultados/producao/<UF>.json`` (resposta ``GnreConfigUF`` do portal)
em perfis ``config/gnre_uf/<receita>/<UF>.json`` com o formato enxuto usado
pelo ``app/services/gnre_uf_config.py``.

Uso::

    python scripts/gerar_config_uf_json.py                    # reconstrói todos
    python scripts/gerar_config_uf_json.py --receita 100102
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services.gnre_uf_config import GNRE_UF_CONFIG_DIR, limpar_cache

RESULTADOS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    'resultados',
    'producao'
)
RECEITA_PADRAO = '100102'

# UFs com integração própria (PCLANC direto — SP/ES). Não geram GNRE nacional.
UF_PCLANC = {'SP', 'ES'}


def _normalizar_exigencia(valor, default='N'):
    """Normaliza S/N/O para string upper; usa default se vazio/None."""
    if valor is None:
        return default
    texto = str(valor).strip().upper()
    return texto if texto in ('S', 'N', 'O') else default


def _extrair_receita(raw, receita):
    """Extrai a receita do raw (SOAP) ou None."""
    for rec in (raw or {}).get('receitas', []):
        if str(rec.get('codigo') or '') == str(receita):
            return rec
    return (raw or {}).get('receitas', [{}])[0] if (raw or {}).get('receitas') else None


def _montar_perfil(uf, receita, meta, config, raw):
    """Monta o dict de perfil no formato do gnre_uf_config."""
    rec = _extrair_receita(raw, receita) or {}
    endereco_obr = (raw or {}).get('endereco_obr') or {}

    # Tipos de documento de origem (com prioridade p/ chave)
    tipos = [
        {'codigo': t.get('codigo'), 'descricao': t.get('descricao') or ''}
        for t in (rec.get('tipos_documentos_origem') or [])
        if t.get('codigo')
    ]
    # Mantém a ordem do portal; a seleção do tipo preferencial fica no loader.
    tipos_ordenados = sorted(
        tipos,
        key=lambda t: ('22', '23', '24', '10', '21', '07', '08').index(t['codigo'])
        if t['codigo'] in ('22', '23', '24', '10', '21', '07', '08') else 99
    )

    detalhamentos = [
        {'codigo': d.get('codigo'), 'descricao': d.get('descricao') or ''}
        for d in (rec.get('detalhamentos_receita') or [])
        if d.get('codigo')
    ]
    produtos = [
        {'codigo': p.get('codigo'), 'descricao': p.get('descricao') or ''}
        for p in (rec.get('produtos') or [])
        if p.get('codigo')
    ]
    campos = []
    for c in (rec.get('campos_adicionais') or []):
        if c.get('codigo'):
            campos.append({
                'codigo': str(c.get('codigo')),
                'titulo': c.get('titulo') or '',
                'tipo': (c.get('tipo') or 'T').upper(),
                'obrigatorio': _normalizar_exigencia(c.get('obrigatorio'), 'N'),
            })

    perfil = {
        # Metadados
        'meta': {
            'uf': uf,
            'contaReceita': str(receita),
            'fonte': meta.get('fonte', 'GnreConfigUF_producao'),
            'gerado_em': meta.get('gerado_em'),
            'disponivel': bool(rec),
            'integracao': 'pclanc' if uf in UF_PCLANC else 'gnre_nacional',
        },
        # Regras da receita
        'documentoOrigem': {
            'exigido': _normalizar_exigencia(rec.get('exige_documento_origem'), 'S'),
            'tipos': tipos_ordenados,
        },
        'detalhamentoReceita': {
            'exigido': _normalizar_exigencia(rec.get('exige_detalhamento_receita'), 'N'),
            'codigos': detalhamentos,
        },
        'produto': {
            'exigido': _normalizar_exigencia(rec.get('exige_produto'), 'N'),
            'codigos': produtos,
        },
        'referencia': {
            'exigido': _normalizar_exigencia(rec.get('exige_periodo_referencia'), 'N'),
            'periodos': [
                {'codigo': p.get('codigo'), 'descricao': p.get('descricao') or ''}
                for p in (rec.get('periodos_apuracao') or [])
                if p.get('codigo')
            ],
            'parcela': _normalizar_exigencia(rec.get('exige_parcela'), 'N'),
        },
        'dataVencimento': _normalizar_exigencia(rec.get('exige_data_vencimento'), 'S'),
        'dataPagamento': _normalizar_exigencia(rec.get('exige_data_pagamento'), 'S'),
        'convenio': _normalizar_exigencia(rec.get('exige_convenio'), 'N'),
        'valorFecp': _normalizar_exigencia(rec.get('exige_valor_fecp'), 'N'),
        'valorExigido': (rec.get('valor_exigido') or 'P').strip().upper() or 'P',
        'contribuinteDestinatario': _normalizar_exigencia(
            rec.get('exige_contribuinte_destinatario'), 'S'
        ),
        'camposAdicionais': campos,
        'aceitaPgPix': _normalizar_exigencia(rec.get('aceita_pg_pix'), 'N'),
        'enderecoObr': {
            'emitCnpj': _normalizar_exigencia(endereco_obr.get('emit_cnpj'), 'N'),
            'emitCpf': _normalizar_exigencia(endereco_obr.get('emit_cpf'), 'N'),
        },
        'tiposGnre': rec.get('tipos_gnre') or ['0'],
    }
    return perfil


def _preservar_campos_manuais(perfil, caminho_existente):
    """Mantém no perfil os campos que o GnreConfigUF NÃO fornece.

    O portal não informa o valor mínimo de guia por UF — esse dado é
    configurado à mão no JSON (ex.: ``MA.json`` ``valorMinimoGuia: 10.00``,
    usado por ``obter_valor_minimo_guia`` para agrupar em guia
    multi-documentos). Sem isso, regenerar o perfil apagava a regra em
    silêncio (visto em 10/11/2026).
    """
    if not os.path.exists(caminho_existente):
        return perfil
    try:
        with open(caminho_existente, 'r', encoding='utf-8') as f:
            existente = json.load(f)
    except (OSError, ValueError):
        return perfil

    for chave, valor in existente.items():
        if chave in ('meta', 'documentoOrigem', 'detalhamentoReceita', 'produto',
                     'referencia', 'dataVencimento', 'dataPagamento', 'convenio',
                     'valorFecp', 'valorExigido', 'contribuinteDestinatario',
                     'camposAdicionais', 'aceitaPgPix', 'enderecoObr', 'tiposGnre'):
            continue  # vieram do portal nesta geração
        perfil.setdefault(chave, valor)
    return perfil


def gerar_uf(uf, receita):
    """Gera o perfil de uma UF a partir do resultado salvo em resultados/producao."""
    caminho_origem = os.path.join(RESULTADOS_DIR, f'{uf}.json')
    if not os.path.exists(caminho_origem):
        print(f"  [!] {uf}: resultado de produção não encontrado em {caminho_origem}")
        return False

    with open(caminho_origem, 'r', encoding='utf-8') as f:
        dados = json.load(f)

    meta = dados.get('meta', {})
    config = dados.get('config', {})
    raw = dados.get('raw', {})

    perfil = _montar_perfil(uf, receita, meta, config, raw)

    destino_dir = os.path.join(GNRE_UF_CONFIG_DIR, str(receita))
    os.makedirs(destino_dir, exist_ok=True)
    destino = os.path.join(destino_dir, f'{uf}.json')
    perfil = _preservar_campos_manuais(perfil, destino)

    with open(destino, 'w', encoding='utf-8') as f:
        json.dump(perfil, f, ensure_ascii=False, indent=2)

    print(f"  [OK] {uf}: salvo em {destino}")
    return True


def main():
    parser = argparse.ArgumentParser(description='Gera perfis GNRE por UF/receita')
    parser.add_argument('--receita', default=RECEITA_PADRAO,
                        help=f'Código da receita (default: {RECEITA_PADRAO})')
    parser.add_argument('--uf', nargs='+', default=[],
                        help='UFs a gerar (default: todas as encontradas em resultados/producao)')
    args = parser.parse_args()

    if args.uf:
        ufs = [u.strip().upper() for u in args.uf if u.strip()]
    else:
        ufs = sorted(
            nome[:-5] for nome in os.listdir(RESULTADOS_DIR)
            if nome.endswith('.json')
        )

    if not ufs:
        print(f"Nenhum resultado encontrado em {RESULTADOS_DIR}.")
        return

    print(f"Gerando perfis para receita {args.receita} ({len(ufs)} UFs):")
    ok = 0
    for uf in ufs:
        if gerar_uf(uf, args.receita):
            ok += 1

    limpar_cache()
    print(f"\nConcluído: {ok}/{len(ufs)} perfis gerados em "
          f"{os.path.join(GNRE_UF_CONFIG_DIR, str(args.receita))}")


if __name__ == '__main__':
    main()