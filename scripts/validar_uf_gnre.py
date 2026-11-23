"""
Script de diagnóstico e validação da configuração GNRE por UF.

Mostra as regras de configuração por UF/receita aplicadas pelo módulo
``config_uf_gnre.py`` (tipos de documento de origem, campos extras
obrigatórios, detalhamento da receita) — útil para validar UF por UF
ANTES de emitir guias, evitando rejeições como 217 (documentoOrigem),
213 (detalhamentoReceita) e 260 (modelo de chave inválido).

Uso:
    python scripts/validar_uf_gnre.py [--uf PR MT SE] [--receita 100102]
                                      [--listar]
"""
import argparse
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services.config_uf_gnre import (
    exige_documento_origem,
    obter_tipo_documento_origem,
    obter_detalhamento_receita,
)
from app.services.campos_adicionais import campos_obrigatorios


def main():
    parser = argparse.ArgumentParser(description='Validação da configuração GNRE por UF')
    parser.add_argument('--uf', nargs='+', help='Siglas das UFs (ex.: PR MT SE RJ RS SC)')
    parser.add_argument('--receita', default='100102', help='Código da receita (padrão: 100102)')
    parser.add_argument('--ambiente', default='homologacao', choices=['homologacao', 'producao'],
                        help='Ambiente do portal (padrão: homologacao)')
    parser.add_argument('--listar', action='store_true',
                        help='Lista todas as UFs disponíveis no CSV de campos adicionais')
    args = parser.parse_args()

    if args.listar:
        print('UFs disponíveis no CSV de campos adicionais (homologação):')
        import csv
        from config.config import BASE_DIR
        caminho = os.path.join(BASE_DIR, 'CamposAdicionais_UF_GNRE_Homologacao.csv')
        ufs = set()
        with open(caminho, 'r', encoding='utf-8-sig') as f:
            reader = csv.DictReader(f, delimiter=';')
            for row in reader:
                ufs.add((row.get('UF') or '').strip().upper())
        print('  ' + ', '.join(sorted(ufs)))
        return

    if not args.uf:
        parser.print_help()
        return

    print('=' * 70)
    print(f'VALIDACAO GNRE POR UF - ambiente: {args.ambiente}')
    print(f'   Receita: {args.receita}')
    print('=' * 70)

    for uf in args.uf:
        uf = uf.upper()
        print(f"\n{'-' * 70}")
        print(f'UF: {uf}')

        usa_doc = exige_documento_origem(uf, args.receita, args.ambiente)
        tipo_doc = obter_tipo_documento_origem(uf, args.receita, args.ambiente)
        detalhe = obter_detalhamento_receita(uf, args.receita, args.ambiente)

        print(f"  exigeDocumentoOrigem: {'SIM' if usa_doc else 'NAO (omitir - usa campoExtra com chave)'}")
        if tipo_doc:
            print(f"  tipoDocumentoOrigem: {tipo_doc}")
        print(f"  detalhamentoReceita: {detalhe if detalhe else 'nao exigido'}")

        campos = campos_obrigatorios(uf, args.receita, args.ambiente)
        if campos:
            print(f'  camposExtras obrigatorios: {len(campos)}')
            for c in campos:
                print(f"    - [{c.codigo}] {c.titulo} (tipo {c.tipo})")
        else:
            print('  camposExtras obrigatorios: nenhum')

    print(f"\n{'=' * 70}")
    print('Validacao concluida.')
    print('Dica: reenvie as guias em ERRO pelo painel /notas apos as correcoes.')


if __name__ == '__main__':
    main()