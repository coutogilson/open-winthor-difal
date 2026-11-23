"""Confere/vincula o fornecedor da SEFAZ de cada UF com o cadastro do Winthor.

É a mesma rotina do botão **Conferir e vincular CNPJs** da tela
``/configuracao/fornecedores`` (``app/services/vinculo_sefaz.py``), aqui como
script — para rodar no servidor ou conferir sem tocar no banco.

Uso:
    python scripts/vincular_cnpj_sefaz.py --conferir        # NÃO grava nada
    python scripts/vincular_cnpj_sefaz.py                   # grava o vínculo
    python scripts/vincular_cnpj_sefaz.py --uf MA MT --conferir
    python scripts/vincular_cnpj_sefaz.py --json

Catálogo dos CNPJs da SEFAZ (onde corrigir um CNPJ):
    # preenche só as UFs que estão SEM CNPJ (o default vem de Config.CNPJ_SEFAZ_UF)
    python scripts/vincular_cnpj_sefaz.py --aplicar-catalogo
    # sobrescreve os CNPJs gravados com os do código (apaga correção feita na tela)
    python scripts/vincular_cnpj_sefaz.py --aplicar-catalogo --forcar

Regras (as mesmas da tela):
- O Oracle é consultado SOMENTE LEITURA (PCFORNEC). Nada é criado no ERP.
- Divergência: o cadastro da tela prevalece; o CNPJ correto é exibido.
- CNPJ ausente no Winthor: o script lista o CNPJ que falta cadastrar.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Mesmo tratamento de scripts/validar_xml_gnre.py: acentos no console do Windows.
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')

from app import create_app  # noqa: E402
from app.models.configuracao import FornecedorUF  # noqa: E402
from app.services import vinculo_sefaz  # noqa: E402


def _montar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='Confere o CNPJ da SEFAZ de cada UF no PCFORNEC (Winthor).'
    )
    parser.add_argument(
        '--conferir', action='store_true',
        help='Só confere: não grava o vínculo nem o resultado (padrão grava).',
    )
    parser.add_argument(
        '--uf', nargs='+', metavar='UF',
        help='Limita a conferência a estas UFs (ex.: --uf MA MT).',
    )
    parser.add_argument('--json', action='store_true', help='Saída em JSON.')
    parser.add_argument(
        '--aplicar-catalogo', action='store_true',
        help=(
            'Aplica o catálogo de CNPJs do código (Config.CNPJ_SEFAZ_UF) às '
            'UFs cadastradas e sai — preenche só as UFs SEM CNPJ.'
        ),
    )
    parser.add_argument(
        '--forcar', action='store_true',
        help=(
            'Com --aplicar-catalogo: sobrescreve o CNPJ já gravado (apaga '
            'correção feita na tela). Sem este flag, só preenche vazio.'
        ),
    )
    return parser


def _aplicar_catalogo(args) -> int:
    """Modo manutenção do catálogo: aplica e sai."""
    alteracoes = vinculo_sefaz.aplicar_catalogo_cnpjs(forcar=args.forcar)
    # O catálogo aplicado à mão fica marcado: o próximo start não reaplica.
    vinculo_sefaz.marcar_catalogo_aplicado()
    catalogo = vinculo_sefaz.catalogo_cnpjs()
    if args.json:
        print(json.dumps({
            'catalogo': catalogo,
            'forcado': args.forcar,
            'alteracoes': [
                {'uf': uf, 'anterior': anterior, 'novo': novo}
                for uf, anterior, novo in alteracoes
            ],
        }, ensure_ascii=False, indent=2))
        return 0

    if not alteracoes:
        print('Catálogo aplicado: nenhuma UF precisou de alteração.')
    else:
        print(f'Catálogo aplicado em {len(alteracoes)} UF(s):')
        for uf, anterior, novo in alteracoes:
            print(f'  {uf}: {anterior or "(vazio)"} -> {vinculo_sefaz.formatar_cnpj(novo)}')
    print(f'Catálogo no código (Config.CNPJ_SEFAZ_UF): {len(catalogo)} UF(s).')
    if not args.forcar:
        print('Dica: para sobrescrever o valor já gravado, use --forcar.')
    return 0


def main(argv=None) -> int:
    args = _montar_parser().parse_args(argv)
    app = create_app()

    with app.app_context():
        if args.aplicar_catalogo:
            return _aplicar_catalogo(args)

        consulta = FornecedorUF.query
        if args.uf:
            ufs = [uf.strip().upper() for uf in args.uf]
            consulta = consulta.filter(FornecedorUF.uf.in_(ufs))
        fornecedores = consulta.order_by(FornecedorUF.uf).all()

        if not fornecedores:
            print('Nenhuma UF cadastrada em fornecedores_uf.')
            return 0

        try:
            resumo = vinculo_sefaz.conferir(
                fornecedores=fornecedores,
                aplicar=not args.conferir,
            )
        except vinculo_sefaz.ErroConsultaWinthor as e:
            print(f'[ERRO] {e}')
            print('Nada foi gravado. Confira .env / config/secrets.toml e a rede.')
            return 2

        if args.json:
            print(json.dumps(
                {
                    'aplicado': not args.conferir,
                    'totais': resumo.totais,
                    'resultados': [
                        {
                            'uf': r.uf,
                            'cnpj_sefaz': r.cnpj_sefaz_formatado,
                            'codfornec_atual': r.codfornec_atual,
                            'cnpj_vinculado': r.cnpj_vinculado_formatado,
                            'codfornec_encontrado': r.codfornec_encontrado,
                            'situacao': r.situacao,
                            'mensagem': r.mensagem,
                            'vinculou': r.vinculou,
                        }
                        for r in resumo.resultados
                    ],
                },
                ensure_ascii=False,
                indent=2,
            ))
            return 0

        largura_uf = 3
        print(
            f'{"UF":<{largura_uf}}  {"CNPJ SEFAZ":<18}  {"COD":>7}  '
            f'{"CNPJ NO WINTHOR":<18}  {"SITUACAO":<22}  MENSAGEM'
        )
        print('-' * 130)
        for r in resumo.resultados:
            print(
                f'{r.uf:<{largura_uf}}  {r.cnpj_sefaz_formatado:<18}  '
                f'{str(r.codfornec_atual or "-"):>7}  '
                f'{r.cnpj_vinculado_formatado or "-":<18}  '
                f'{r.rotulo:<22}  {r.mensagem}'
            )
        print('-' * 130)
        modo = 'CONFERENCIA (nada gravado)' if args.conferir else 'APLICADO'
        print(f'{modo}: {resumo.resumo_texto()}.')

        if resumo.faltantes:
            print('\nCNPJ da SEFAZ a cadastrar no Winthor:')
            for r in resumo.faltantes:
                print(f'  {r.uf}: {r.cnpj_sefaz_formatado}')
        if resumo.divergentes:
            print('\nVínculo divergente (cadastro da tela mantido):')
            for r in resumo.divergentes:
                print(
                    f'  {r.uf}: vinculado {r.codfornec_atual} '
                    f'(CNPJ {r.cnpj_vinculado_formatado or "?"}), '
                    f'CNPJ correto {r.cnpj_sefaz_formatado}'
                )

    return 0


if __name__ == '__main__':
    sys.exit(main())
