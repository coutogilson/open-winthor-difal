"""Consulta a configuração oficial de UFs/receitas no portal GNRE.

Usa o serviço SOAP ``GnreConfigUF`` para obter, por UF/receita:

- ``exigeDocumentoOrigem`` + ``tiposDocumentosOrigem`` (códigos aceitos);
- ``exigeDetalhamentoReceita`` + ``detalhamentosReceita``;
- ``exigeCamposAdicionais`` + campos (codigo, titulo, tipo, obrigatorio);
- ``valorExigido``, ``exigeValorFecp``, ``exigeContribuinteDestinatario``,
  ``exigeDataVencimento``, ``exigeDataPagamento``, ``exigePeriodoReferencia``.

Redundância de canais (default ``--ambiente ambos``):
- Roda em HOMOLOGAÇÃO e PRODUÇÃO (as UFs podem estar indisponíveis em um
  canal e disponíveis no outro);
- Salva cada resultado em ``resultados/<ambiente>/<UF>.json``;
- Ao final, imprime um resumo comparando os dois canais e destacando
  divergências de configuração.

Uso::

    python scripts/consultar_config_uf.py
    python scripts/consultar_config_uf.py --ambiente homologacao
    python scripts/consultar_config_uf.py --ambiente ambos --uf AC RJ PR
    python scripts/consultar_config_uf.py --receita 100102 --uf todas

"""
import argparse
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app

app = create_app()

UFS_PADRAO = [
    'AC', 'AL', 'AM', 'AP', 'BA', 'CE', 'DF', 'ES', 'GO', 'MA',
    'MG', 'MS', 'MT', 'PA', 'PB', 'PE', 'PI', 'PR', 'RJ', 'RN',
    'RO', 'RR', 'RS', 'SC', 'SE', 'SP', 'TO',
]
RECEITA_PADRAO = '100102'
RESULTADOS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    'resultados'
)


def _salvar_resultado(ambiente, uf, conteudo):
    """Salva o resultado da UF no ambiente em resultados/<ambiente>/<UF>.json."""
    destino = os.path.join(RESULTADOS_DIR, ambiente)
    os.makedirs(destino, exist_ok=True)
    caminho = os.path.join(destino, f'{uf}.json')
    with open(caminho, 'w', encoding='utf-8') as f:
        json.dump(conteudo, f, ensure_ascii=False, indent=2)
    return caminho


def _extrair_resumo_receita(rec):
    """Extrai um resumo enxuto de uma receita para o comparativo entre canais."""
    return {
        'codigo': rec.get('codigo'),
        'descricao': rec.get('descricao'),
        'exige_documento_origem': rec.get('exige_documento_origem'),
        'tipos_documentos_origem': rec.get('tipos_documentos_origem') or [],
        'exige_detalhamento_receita': rec.get('exige_detalhamento_receita'),
        'detalhamentos_receita': rec.get('detalhamentos_receita') or [],
        'exige_campos_adicionais': rec.get('exige_campos_adicionais'),
        'campos_adicionais': rec.get('campos_adicionais') or [],
        'exige_contribuinte_destinatario': rec.get('exige_contribuinte_destinatario'),
        'exige_data_vencimento': rec.get('exige_data_vencimento'),
        'exige_data_pagamento': rec.get('exige_data_pagamento'),
        'exige_periodo_referencia': rec.get('exige_periodo_referencia'),
        'exige_periodo_apuracao': rec.get('exige_periodo_apuracao'),
        'exige_produto': rec.get('exige_produto'),
        'exige_convenio': rec.get('exige_convenio'),
        'exige_valor_fecp': rec.get('exige_valor_fecp'),
        'valor_exigido': rec.get('valor_exigido'),
        'aceita_pg_pix': rec.get('aceita_pg_pix'),
        'endereco_obr': rec.get('endereco_obr'),
    }


def _comparar_canais(homo, prod):
    """Compara os resumos de homologação e produção e lista divergências."""
    divergencias = []
    homo_recs = {r.get('codigo'): r for r in (homo or {}).get('receitas', [])}
    prod_recs = {r.get('codigo'): r for r in (prod or {}).get('receitas', [])}

    for codigo in sorted(set(homo_recs) | set(prod_recs)):
        oh = homo_recs.get(codigo)
        op = prod_recs.get(codigo)
        if oh is None or op is None:
            divergencias.append(
                f"receita {codigo}: disponível apenas em "
                f"{'homologação' if oh else 'produção'}"
            )
            continue
        for chave in [
            'exige_documento_origem', 'exige_detalhamento_receita',
            'exige_campos_adicionais', 'exige_contribuinte_destinatario',
            'exige_data_vencimento', 'exige_data_pagamento',
            'exige_periodo_referencia', 'exige_periodo_apuracao',
            'exige_produto', 'exige_convenio', 'exige_valor_fecp',
            'valor_exigido', 'aceita_pg_pix',
        ]:
            vh, vp = oh.get(chave), op.get(chave)
            if vh != vp:
                divergencias.append(
                    f"receita {codigo} {chave}: hom={vh} prod={vp}"
                )
        # Campos adicionais
        cam_h = {(c.get('codigo'), c.get('titulo'), c.get('tipo'), c.get('obrigatorio'))
                 for c in oh.get('campos_adicionais', [])}
        cam_p = {(c.get('codigo'), c.get('titulo'), c.get('tipo'), c.get('obrigatorio'))
                 for c in op.get('campos_adicionais', [])}
        if cam_h != cam_p:
            faltam_h = cam_h - cam_p
            faltam_p = cam_p - cam_h
            if faltam_h:
                divergencias.append(
                    f"receita {codigo} campos adicionais só na homologação: {faltam_h}"
                )
            if faltam_p:
                divergencias.append(
                    f"receita {codigo} campos adicionais só na produção: {faltam_p}"
                )
        # Tipos de documento de origem
        tip_h = {t.get('codigo'): t.get('descricao') for t in oh.get('tipos_documentos_origem', [])}
        tip_p = {t.get('codigo'): t.get('descricao') for t in op.get('tipos_documentos_origem', [])}
        if tip_h != tip_p:
            divergencias.append(
                f"receita {codigo} tiposDocumentosOrigem: hom={tip_h} prod={tip_p}"
            )
    return divergencias


def _imprimir_receita(uf, ambiente, config):
    """Imprime o detalhamento por receita no terminal."""
    if config is None:
        print(f"  (sem retorno — serviço indisponível ou erro)")
        return
    print(f"  situacao: {config.get('situacao')}")
    for rec in config.get('receitas', []):
        print(f"  receita: {rec.get('codigo')} - {rec.get('descricao')}")
        print(f"    exigeDocumentoOrigem: {rec.get('exige_documento_origem')}")
        tipos = rec.get('tipos_documentos_origem') or []
        print(f"    tiposDocumentosOrigem ({len(tipos)}):")
        for t in tipos:
            print(f"      - {t.get('codigo')} = {t.get('descricao')}")
        print(f"    exigeDetalhamentoReceita: {rec.get('exige_detalhamento_receita')}")
        for d in rec.get('detalhamentos_receita') or []:
            print(f"      - {d.get('codigo')} = {d.get('descricao')}")
        print(f"    exigeCamposAdicionais: {rec.get('exige_campos_adicionais')}")
        for c in rec.get('campos_adicionais') or []:
            print(
                f"      - [{c.get('codigo')}] {c.get('titulo')} "
                f"(tipo {c.get('tipo')}, obrigatorio={c.get('obrigatorio')})"
            )
        for campo in ['exige_contribuinte_destinatario', 'exige_data_vencimento',
                      'exige_data_pagamento', 'exige_periodo_referencia',
                      'exige_valor_fecp', 'valor_exigido']:
            print(f"    {campo}: {rec.get(campo)}")


def consultar_uf(uf, receita, ambiente):
    """Consulta a configuração de uma UF/receita em um ambiente.

    Retorna dict com o resultado do SOAP (ou None em erro) e o caminho
    do arquivo salvo.
    """
    from app.services.gnre_service import GNREService

    gnre = GNREService(ambiente=ambiente)

    try:
        config = gnre.consultar_config_uf(uf, receita)
    except Exception as e:
        print(f"  ERRO: {e}")
        return None, None

    if config is None:
        return None, None

    conteudo = {
        'meta': {
            'uf': uf,
            'receita': receita,
            'ambiente': ambiente,
            'gerado_em': datetime.datetime.now().isoformat(timespec='seconds'),
            'fonte': f'GnreConfigUF_{ambiente}',
            'disponivel': True,
        },
        'config': _extrair_resumo_receita(config.get('receitas', [{}])[0])
                  if config.get('receitas') else {},
        'raw': config,
    }
    # Disponibilidade: se receitas vazio e situacao != sucesso, UF indisponível
    if not config.get('receitas'):
        conteudo['meta']['disponivel'] = False

    caminho = _salvar_resultado(ambiente, uf, conteudo)
    return config, caminho


def main():
    parser = argparse.ArgumentParser(description='Consulta config GNRE por UF/receita')
    parser.add_argument(
        '--ambiente', choices=['homologacao', 'producao', 'ambos'],
        default='ambos', help='Ambiente(s) a consultar (default: ambos)'
    )
    parser.add_argument(
        '--uf', nargs='+', default=[],
        help='Siglas das UFs (default: todas as 27)'
    )
    parser.add_argument(
        '--receita', default=RECEITA_PADRAO,
        help=f'Código da receita (default: {RECEITA_PADRAO})'
    )
    args = parser.parse_args()

    ufs = [u.strip().upper() for u in args.uf if u.strip()]
    if not ufs or 'TODAS' in ufs:
        ufs = UFS_PADRAO

    ambientes = ['homologacao', 'producao'] if args.ambiente == 'ambos' else [args.ambiente]

    print(f"Código da receita: {args.receita}")
    print(f"UFs ({len(ufs)}): {', '.join(ufs)}")
    print(f"Ambiente(s): {', '.join(ambientes)}")
    print(f"Salvando resultados em: {RESULTADOS_DIR}")
    print()

    resumos = {}  # uf -> {ambiente: config(sem raw)}

    for uf in ufs:
        print('=' * 70)
        print(f"CONFIG UF {uf} / receita {args.receita}")
        print('=' * 70)
        resumos.setdefault(uf, {})
        for ambiente in ambientes:
            print(f"\n--- Ambiente: {ambiente.upper()} ---")
            config, caminho = consultar_uf(uf, args.receita, ambiente)
            if config is not None:
                print(f"  (salvo em {caminho})")
                _imprimir_receita(uf, ambiente, config)
                resumos[uf][ambiente] = _extrair_resumo_receita(
                    config.get('receitas', [{}])[0]
                ) if config.get('receitas') else None
            else:
                print("  (sem retorno — UF/serviço indisponível neste canal)")
                resumos[uf][ambiente] = None

    # ---- Comparativo entre canais ----
    if len(ambientes) == 2:
        print('\n' + '=' * 70)
        print("COMPARATIVO HOMOLOGAÇÃO × PRODUÇÃO (divergências)")
        print('=' * 70)
        encontrou_divergencia = False
        for uf in ufs:
            homo_cfg = resumos.get(uf, {}).get('homologacao')
            prod_cfg = resumos.get(uf, {}).get('producao')
            if homo_cfg is None and prod_cfg is None:
                continue
            # Converte resumo simples para o formato esperado por _comparar_canais
            homo_like = {'receitas': [homo_cfg]} if homo_cfg else {'receitas': []}
            prod_like = {'receitas': [prod_cfg]} if prod_cfg else {'receitas': []}
            divs = _comparar_canais(homo_like, prod_like)
            if divs:
                encontrou_divergencia = True
                print(f"\nUF {uf}:")
                for d in divs:
                    # Sem emoji: console cp1252 (Windows) não suporta ⚠/✅
                    print(f"  [!] {d}")
            else:
                print(f"\nUF {uf}: configurações idênticas nos dois canais [OK]")
        if not encontrou_divergencia:
            print("\nNenhuma divergência de configuração detectada (ou todas as UFs indisponíveis).")

    print("\nConsulta concluída.")


if __name__ == '__main__':
    main()