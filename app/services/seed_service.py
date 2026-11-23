"""Serviço de inicialização de dados padrão (seed).

Centraliza a criação dos dados padrão do sistema:
- Parâmetros de lançamento (tabela ``parametros_lancamento``)
- Fornecedores SEFAZ por UF — **bootstrap** de ``Config.FORNECEDORES_UF``
  (código; a lista saiu do ``config.toml`` em 23/11/2026). Só CRIA a UF que
  não existe: o vínculo que vale é o do cadastro da tela, feito pelo CNPJ
- CNPJ da SEFAZ de cada UF (``Config.CNPJ_SEFAZ_UF``)

É executado automaticamente pelo ``create_app()`` (ou seja, ao rodar
``python run.py`` ou ``python scripts/iniciar_sistema.py``) e também pelo
``scripts/inicializar_banco.py``.

A operação é **idempotente** e **conservadora** (revisado em 23/11/2026):

- cria a linha da UF que não existe;
- preenche campo VAZIO (``codconta``, ``historico_padrao``, ``cnpj_sefaz``);
- **não sobrescreve** ``codfornec``/``fornecedor`` já cadastrados;
- realinha o CNPJ da SEFAZ quando o catálogo do CÓDIGO mudou
  (``vinculo_sefaz.sincronizar_catalogo_no_startup``).

O motivo da mudança: a tela /configuracao/fornecedores passou a ser capaz de
VINCULAR o fornecedor da UF pelo CNPJ da SEFAZ (``vinculo_sefaz``). Se o seed
continuasse reaplicando o ``config.toml`` a cada subida, o vínculo feito na
tela seria desfeito no primeiro restart — e o ``config.toml`` do servidor nem
é atualizado pelo deploy. Então o cadastro da tela prevalece; o arquivo só
serve para criar o que falta.
"""
from app import db
from app.models.configuracao import FornecedorUF, ParametroLancamento
from app.services.vinculo_sefaz import sincronizar_catalogo_no_startup
from config.config import Config


def inicializar_dados_padrao(verbose: bool = False) -> None:
    """Cria/sincroniza os dados padrão do sistema.

    Args:
        verbose: se ``True``, imprime o progresso no console (uso em scripts).
            Se ``False`` (uso no ``create_app``), opera silenciosamente.
    """
    # ----------------------------------------------------------
    # Parâmetros padrão de lançamento
    # ----------------------------------------------------------
    if not ParametroLancamento.query.first():
        db.session.add(ParametroLancamento())
        _log("Parametros de lancamento criados", verbose)

    # ----------------------------------------------------------
    # Fornecedores padrão por UF (BOOTSTRAP do código)
    # Estrutura: { UF: (codfornec, nome) }
    # ----------------------------------------------------------
    fornecedores_padrao = Config.FORNECEDORES_UF

    if not fornecedores_padrao:
        _log(
            "[AVISO] Config.FORNECEDORES_UF vazio: nenhuma UF sera criada. "
            "O cadastro continua funcionando para as UFs ja existentes.",
            verbose,
        )

    for uf, (codfornec, nome) in sorted(fornecedores_padrao.items()):
        fornecedor = FornecedorUF.query.filter_by(uf=uf).first()
        historico_padrao = f"{Config.HISTORICO_PADRAO} - {uf}"

        if not fornecedor:
            # Criar novo fornecedor (o CNPJ da SEFAZ entra no passo do catálogo,
            # abaixo — uma única função preenche as UFs sem CNPJ).
            db.session.add(
                FornecedorUF(
                    uf=uf,
                    codfornec=codfornec,
                    fornecedor=nome,
                    codconta=Config.CODCONTA_PADRAO,
                    historico_padrao=historico_padrao,
                )
            )
            _log(f"Fornecedor {uf} criado", verbose)
            continue

        # Linha existente: o cadastro da TELA prevalece. Só completamos o que
        # está vazio (ver docstring do módulo).
        alterado = False
        if not fornecedor.codconta:
            fornecedor.codconta = Config.CODCONTA_PADRAO
            alterado = True
        if not fornecedor.historico_padrao:
            fornecedor.historico_padrao = historico_padrao
            alterado = True

        if alterado:
            _log(f"Fornecedor {uf}: campos vazios completados", verbose)
        else:
            _log(f"Fornecedor {uf} ja esta cadastrado", verbose)

    # ----------------------------------------------------------
    # Catálogo de CNPJ da SEFAZ
    # ----------------------------------------------------------
    # Fonte única: ``vinculo_sefaz.sincronizar_catalogo_no_startup``. Enquanto
    # o catálogo do código não muda, só PREENCHE UF sem CNPJ (o valor editado
    # na tela manda); quando muda, realinha as UFs em que ele difere do
    # gravado — foi o que faltou para a correção de MA/MT chegar ao servidor.
    alteracoes = sincronizar_catalogo_no_startup(commit=False)
    if alteracoes:
        _log(
            "CNPJ da SEFAZ alinhado ao catálogo para: "
            + ", ".join(
                f"{uf} ({anterior or 'vazio'} -> {novo})"
                for uf, anterior, novo in alteracoes
            ),
            verbose,
        )

    db.session.commit()


def _log(mensagem: str, verbose: bool) -> None:
    """Imprime a mensagem apenas quando verbose for True."""
    if verbose:
        print(mensagem)
