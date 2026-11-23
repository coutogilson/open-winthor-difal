"""Vínculo do fornecedor da SEFAZ de cada UF com o cadastro do Winthor.

Pedido do usuário (23/11/2026): *"Crie um script executável na tela de cadastro
para vincular o CNPJ da SEFAZ de cada UF e ao cadastro de fornecedor no
Oracle/Winthor. Hoje preciso cadastrar no Oracle e vincular manualmente na
tela. Em caso de divergência, deve prevalecer o cadastro do usuário, mas com
alerta (badge amarela) de divergência e informar o CNPJ 'correto'. Em caso de
ausência de cadastro no Winthor, orientar o usuário o CNPJ faltante para
cadastrar."*

O que a conferência faz, por UF cadastrada em ``fornecedores_uf``:

1. pega o CNPJ da SEFAZ da UF (``FornecedorUF.cnpj_sefaz``);
2. procura no PCFORNEC o fornecedor com esse CNPJ (CGC do ERP vem com máscara,
   então a comparação é por dígitos);
3. compara com o fornecedor que a TELA tem vinculado (``codfornec``) e conclui:

   ``OK``          o fornecedor vinculado tem o CNPJ da SEFAZ;
   ``DIVERGENTE``  existe fornecedor com o CNPJ da SEFAZ, mas o vínculo da
                   tela aponta para outro — **o cadastro da tela prevalece**
                   (nada é sobrescrito) e a tela mostra o CNPJ correto;
   ``AUSENTE``     não há fornecedor com o CNPJ da SEFAZ no ERP — a tela
                   orienta o CNPJ que falta cadastrar;
   ``VINCULADO``   o vínculo da tela apontava para um código que não existe
                   (ou está excluído) no ERP: foi vinculado ao fornecedor
                   achado pelo CNPJ (único achado) — é o único caso que grava;
   ``AMBIGUO``     o CNPJ da SEFAZ está em mais de um cadastro do ERP e o
                   vínculo atual não é um deles — não adivinha, lista os
                   candidatos;
   ``INVALIDO``    o CNPJ gravado não passa no dígito verificador;
   ``SEM_CNPJ``    a UF ainda não tem o CNPJ da SEFAZ cadastrado.

Regras de segurança (valem para todo o sistema, ver .clinerules):

- **Nada é escrito no Oracle.** As duas queries de ``query_registry``
  (``QUERY_BUSCAR_FORNECEDOR_POR_CNPJ`` / ``..._POR_CODIGO``) são ``LEITURA``;
  criar fornecedor no ERP continua sendo trabalho humano no Winthor.
- A escrita é só no SQLite local (o vínculo da UF e o resultado da
  conferência), e o vínculo só é refeito quando o código atual não existe
  mais no ERP.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
from datetime import datetime

import oracledb

from app import db
from app.models.configuracao import ConfiguracaoSistema, FornecedorUF
from app.services.logger_setup import get_logger
from app.services.query_registry import (
    QUERY_BUSCAR_FORNECEDOR_POR_CNPJ,
    QUERY_BUSCAR_FORNECEDOR_POR_CODIGO,
)
from config.config import Config

logger = get_logger('vinculo_sefaz', arquivo='app')


# ---------------------------------------------------------------------------
# Situações da conferência (gravadas em FornecedorUF.cnpj_situacao)
# ---------------------------------------------------------------------------
OK = 'OK'
VINCULADO = 'VINCULADO'
DIVERGENTE = 'DIVERGENTE'
AUSENTE = 'AUSENTE'
AMBIGUO = 'AMBIGUO'
INVALIDO = 'INVALIDO'
SEM_CNPJ = 'SEM_CNPJ'
# Só existe em conferência a seco (scripts/vincular_cnpj_sefaz.py --conferir):
# o vínculo seria feito, mas não foi gravado.
VINCULAVEL = 'VINCULAVEL'

ROTULOS = {
    OK: 'OK',
    VINCULADO: 'Vinculado',
    DIVERGENTE: 'Divergente',
    AUSENTE: 'CNPJ não cadastrado',
    AMBIGUO: 'CNPJ em vários cadastros',
    INVALIDO: 'CNPJ inválido',
    SEM_CNPJ: 'Sem CNPJ da SEFAZ',
    VINCULAVEL: 'A vincular',
}

# Classificação visual usada pela tela (app/templates/configuracao/fornecedores.html)
# e pelo script de linha de comando. "amarela" é o pedido explícito do usuário
# para a divergência.
CORES = {
    OK: 'success',
    VINCULADO: 'info',
    DIVERGENTE: 'warning',
    AUSENTE: 'danger',
    AMBIGUO: 'warning',
    INVALIDO: 'warning',
    SEM_CNPJ: 'secondary',
    VINCULAVEL: 'info',
}


class ErroConsultaWinthor(RuntimeError):
    """O ERP não respondeu — não confundir com "fornecedor não cadastrado"."""


# ---------------------------------------------------------------------------
# CNPJ: limpeza, formatação e dígito verificador
# ---------------------------------------------------------------------------
def limpar_cnpj(valor) -> str:
    """Devolve só os dígitos do CNPJ (o CGC do ERP vem com máscara)."""
    if valor is None:
        return ''
    return ''.join(c for c in str(valor) if c.isdigit())


def formatar_cnpj(cnpj) -> str:
    """Formata 14 dígitos como 00.000.000/0000-00 ('' quando inválido)."""
    digitos = limpar_cnpj(cnpj)
    if len(digitos) != 14:
        return digitos
    return f'{digitos[:2]}.{digitos[2:5]}.{digitos[5:8]}/{digitos[8:12]}-{digitos[12:]}'


def _digito_verificador(digitos: str, pesos: list[int]) -> int:
    soma = sum(int(d) * p for d, p in zip(digitos, pesos))
    resto = soma % 11
    return 0 if resto < 2 else 11 - resto


def cnpj_valido(cnpj) -> bool:
    """Valida os 14 dígitos e os dois dígitos verificadores do CNPJ."""
    digitos = limpar_cnpj(cnpj)
    if len(digitos) != 14 or len(set(digitos)) == 1:
        return False
    dv1 = _digito_verificador(digitos, [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2])
    dv2 = _digito_verificador(digitos, [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2])
    return digitos[12] == str(dv1) and digitos[13] == str(dv2)


# ---------------------------------------------------------------------------
# Consulta ao ERP (SOMENTE LEITURA)
# ---------------------------------------------------------------------------
class ConsultaWinthorFornecedor:
    """Consultas de leitura no PCFORNEC.

    A conexão tem de ser aberta explicitamente (``abrir``) para que o erro de
    ERP indisponível apareça UMA vez, antes de qualquer UF ser conferida —
    e não como "CNPJ não cadastrado" em todas elas.

    Os métodos recebem/entregam chaves em minúsculas
    (``codfornec``/``fornecedor``/``cgc``/``excluido``).
    """

    def __init__(self, conectar=None):
        self._conectar = conectar or self._conectar_padrao
        self._conn = None
        self._cache_codigo: dict = {}

    @staticmethod
    def _conectar_padrao():
        return oracledb.connect(
            user=Config.ORACLE_USER,
            password=Config.ORACLE_PASSWORD,
            dsn=oracledb.makedsn(
                host=Config.ORACLE_HOST,
                port=Config.ORACLE_PORT,
                service_name=Config.ORACLE_SERVICE,
            ),
        )

    def abrir(self):
        try:
            self._conn = self._conectar()
        except oracledb.Error as e:
            erro, = e.args
            raise ErroConsultaWinthor(
                f'Não foi possível conectar ao Winthor: {erro.code} - {erro.message}'
            ) from e
        except Exception as e:  # credenciais ausentes, rede, DSN inválido...
            raise ErroConsultaWinthor(
                f'Não foi possível conectar ao Winthor: {e}'
            ) from e
        return self

    def fechar(self):
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    # -------------------------------------------------- internos
    def _consultar(self, sql: str, binds: dict) -> list[dict]:
        if self._conn is None:
            raise ErroConsultaWinthor('Consulta ao Winthor sem conexão aberta.')
        try:
            cursor = self._conn.cursor()
            try:
                cursor.execute(sql, binds)
                colunas = [c[0].lower() for c in cursor.description]
                return [dict(zip(colunas, row)) for row in cursor.fetchall()]
            finally:
                cursor.close()
        except oracledb.Error as e:
            erro, = e.args
            raise ErroConsultaWinthor(
                f'Erro na consulta ao Winthor (PCFORNEC): {erro.code} - {erro.message}'
            ) from e

    # -------------------------------------------------- API
    def por_cnpj(self, cnpj: str) -> list[dict]:
        """Todos os fornecedores cujo CGC tem os dígitos do CNPJ informado."""
        digitos = limpar_cnpj(cnpj)
        if not digitos:
            return []
        return [
            self._normalizar(reg)
            for reg in self._consultar(
                QUERY_BUSCAR_FORNECEDOR_POR_CNPJ, {'cnpj': digitos}
            )
        ]

    def por_codfornec(self, codfornec) -> dict | None:
        """Fornecedor pelo código, ou None se o código não existe no ERP."""
        if codfornec in (None, ''):
            return None
        if codfornec in self._cache_codigo:
            return self._cache_codigo[codfornec]
        registros = self._consultar(
            QUERY_BUSCAR_FORNECEDOR_POR_CODIGO, {'codfornec': int(codfornec)}
        )
        achado = self._normalizar(registros[0]) if registros else None
        self._cache_codigo[codfornec] = achado
        return achado

    @staticmethod
    def _normalizar(reg: dict) -> dict:
        data_exclusao = reg.get('dtexclusao')
        return {
            'codfornec': int(reg['codfornec']),
            'fornecedor': str(reg.get('fornecedor') or '').strip(),
            'cgc': limpar_cnpj(reg.get('cgc')),
            'excluido': data_exclusao is not None,
            'data_exclusao': data_exclusao,
        }


# ---------------------------------------------------------------------------
# Resultado
# ---------------------------------------------------------------------------
@dataclasses.dataclass
class ResultadoUF:
    """Conclusão da conferência de UMA UF."""

    uf: str
    cnpj_sefaz: str = ''
    codfornec_atual: int | None = None
    fornecedor_atual: str = ''
    cnpj_vinculado: str = ''
    codfornec_encontrado: int | None = None
    fornecedor_encontrado: str = ''
    candidatos: list = dataclasses.field(default_factory=list)
    situacao: str = SEM_CNPJ
    mensagem: str = ''
    vinculou: bool = False

    @property
    def cnpj_sefaz_formatado(self) -> str:
        return formatar_cnpj(self.cnpj_sefaz)

    @property
    def cnpj_vinculado_formatado(self) -> str:
        return formatar_cnpj(self.cnpj_vinculado)

    @property
    def rotulo(self) -> str:
        return ROTULOS.get(self.situacao, self.situacao)

    @property
    def cor(self) -> str:
        return CORES.get(self.situacao, 'secondary')

    @property
    def falta_cadastrar(self) -> bool:
        """CNPJ que o usuário precisa cadastrar no Winthor."""
        return self.situacao == AUSENTE


@dataclasses.dataclass
class ResumoConferencia:
    """Resultado da conferência de todas as UFs."""

    resultados: list[ResultadoUF] = dataclasses.field(default_factory=list)

    @property
    def totais(self) -> dict:
        totais = {chave: 0 for chave in ROTULOS}
        for resultado in self.resultados:
            totais[resultado.situacao] = totais.get(resultado.situacao, 0) + 1
        return totais

    @property
    def faltantes(self) -> list[ResultadoUF]:
        return [r for r in self.resultados if r.falta_cadastrar]

    @property
    def divergentes(self) -> list[ResultadoUF]:
        return [r for r in self.resultados if r.situacao == DIVERGENTE]

    def resumo_texto(self) -> str:
        """Frase de retorno para o flash da tela."""
        t = self.totais
        partes = []
        if t.get(OK):
            partes.append(f'{t[OK]} OK')
        if t.get(VINCULADO):
            partes.append(f'{t[VINCULADO]} vinculada(s) pelo CNPJ')
        if t.get(VINCULAVEL):
            partes.append(f'{t[VINCULAVEL]} a vincular')
        if t.get(DIVERGENTE):
            partes.append(f'{t[DIVERGENTE]} divergente(s)')
        if t.get(AUSENTE):
            partes.append(f'{t[AUSENTE]} com CNPJ não cadastrado no Winthor')
        if t.get(AMBIGUO):
            partes.append(f'{t[AMBIGUO]} com CNPJ em vários cadastros')
        if t.get(INVALIDO):
            partes.append(f'{t[INVALIDO]} com CNPJ inválido')
        if t.get(SEM_CNPJ):
            partes.append(f'{t[SEM_CNPJ]} sem CNPJ da SEFAZ')
        return '; '.join(partes) if partes else 'Nenhuma UF cadastrada.'


# ---------------------------------------------------------------------------
# Conferência
# ---------------------------------------------------------------------------
def conferir(
    fornecedores: list | None = None,
    consulta: ConsultaWinthorFornecedor | None = None,
    aplicar: bool = True,
) -> ResumoConferencia:
    """Confere (e, se ``aplicar``, grava) o vínculo de cada UF.

    Args:
        fornecedores: linhas de ``FornecedorUF``. Sem argumento, usa todas.
        consulta: fonte de consulta ao PCFORNEC. Injetável para teste (um
            objeto com ``abrir``/``fechar``/``por_cnpj``/``por_codfornec``);
            sem argumento, abre uma conexão Oracle de LEITURA. Quando injetada,
            NÃO é fechada aqui (quem abriu, fecha).
        aplicar: ``False`` só CONFERE (nenhuma gravação no SQLite, nenhum
            commit) — usado por ``scripts/vincular_cnpj_sefaz.py --conferir``.

    Raises:
        ErroConsultaWinthor: ERP indisponível ou erro na consulta.
    """
    if fornecedores is None:
        fornecedores = FornecedorUF.query.order_by(FornecedorUF.uf).all()

    propria = consulta is None
    if propria:
        consulta = ConsultaWinthorFornecedor()
        consulta.abrir()

    try:
        resultados = []
        for fornecedor in fornecedores:
            try:
                resultados.append(_conferir_uf(fornecedor, consulta, aplicar))
            except Exception:
                if aplicar:
                    db.session.rollback()
                raise
        if aplicar:
            db.session.commit()
        return ResumoConferencia(resultados=resultados)
    finally:
        if propria:
            consulta.fechar()


def _conferir_uf(fornecedor: FornecedorUF, consulta, aplicar: bool) -> ResultadoUF:
    """Aplica as regras de vínculo a uma UF (ver docstring do módulo)."""
    cnpj = limpar_cnpj(fornecedor.cnpj_sefaz)
    resultado = ResultadoUF(
        uf=fornecedor.uf,
        cnpj_sefaz=cnpj,
        codfornec_atual=fornecedor.codfornec,
        fornecedor_atual=fornecedor.fornecedor or '',
    )

    if not cnpj:
        resultado.situacao = SEM_CNPJ
        resultado.mensagem = (
            'Sem CNPJ da SEFAZ cadastrado: informe o CNPJ desta UF para '
            'conferir o vínculo com o Winthor.'
        )
        return _gravar(fornecedor, resultado, aplicar)

    if not cnpj_valido(cnpj):
        resultado.situacao = INVALIDO
        resultado.mensagem = (
            f'CNPJ {formatar_cnpj(cnpj)} inválido (dígito verificador não '
            'confere). Confira o CNPJ da SEFAZ desta UF.'
        )
        return _gravar(fornecedor, resultado, aplicar)

    # Fornecedor que a TELA tem vinculado (pode não existir mais no ERP).
    atual = consulta.por_codfornec(fornecedor.codfornec)
    atual_ativo = bool(atual and not atual['excluido'])
    resultado.cnpj_vinculado = atual['cgc'] if atual else ''

    # Fornecedor(es) do ERP com o CNPJ oficial da SEFAZ.
    candidatos = consulta.por_cnpj(cnpj)
    ativos = [c for c in candidatos if not c['excluido']]
    resultado.candidatos = ativos
    if ativos:
        resultado.codfornec_encontrado = ativos[0]['codfornec']
        resultado.fornecedor_encontrado = ativos[0]['fornecedor']

    # ---- regra 1: o vínculo da tela já está correto -----------------------
    if atual_ativo and atual['cgc'] == cnpj:
        resultado.situacao = OK
        resultado.mensagem = (
            f'CNPJ confere: {formatar_cnpj(cnpj)} no fornecedor '
            f'{atual["codfornec"]}.'
        )
        return _gravar(fornecedor, resultado, aplicar)

    # ---- regra 2: existe fornecedor com o CNPJ da SEFAZ -------------------
    if ativos:
        if atual_ativo:
            # O cadastro da TELA prevalece: NÃO sobrescreve.
            resultado.situacao = DIVERGENTE
            if len(ativos) > 1:
                codigos = ', '.join(str(c['codfornec']) for c in ativos)
                resultado.mensagem = (
                    f'Vínculo da tela: {atual["codfornec"]} com CNPJ '
                    f'{formatar_cnpj(atual["cgc"])}. O CNPJ da SEFAZ '
                    f'{formatar_cnpj(cnpj)} está em {len(ativos)} cadastros '
                    f'({codigos}). Cadastro da tela mantido — ajuste o vínculo '
                    'se necessário.'
                )
            else:
                resultado.mensagem = (
                    f'Vínculo da tela: {atual["codfornec"]} com CNPJ '
                    f'{formatar_cnpj(atual["cgc"])}, diferente do CNPJ da '
                    f'SEFAZ ({formatar_cnpj(cnpj)}, fornecedor '
                    f'{ativos[0]["codfornec"]}). Cadastro da tela mantido — '
                    'o CNPJ correto é o da SEFAZ.'
                )
            return _gravar(fornecedor, resultado, aplicar)

        unico = len(ativos) == 1
        if not unico:
            codigos = ', '.join(str(c['codfornec']) for c in ativos)
            resultado.situacao = AMBIGUO
            resultado.mensagem = (
                f'CNPJ da SEFAZ {formatar_cnpj(cnpj)} está em {len(ativos)} '
                f'cadastros do Winthor ({codigos}). Vínculo não alterado — '
                'escolha o fornecedor correto no cadastro desta UF.'
            )
            return _gravar(fornecedor, resultado, aplicar)

        # Vínculo atual inválido (inexistente/excluído): o único fornecedor
        # com o CNPJ da SEFAZ é a resposta.
        alvo = ativos[0]
        motivo_atual = (
            f'o código atual ({fornecedor.codfornec}) está excluído no Winthor'
            if atual else f'o código atual ({fornecedor.codfornec}) não existe no Winthor'
        )
        if aplicar:
            fornecedor.codfornec = alvo['codfornec']
            fornecedor.fornecedor = (alvo['fornecedor'] or fornecedor.fornecedor)[:200]
            resultado.vinculou = True
        resultado.situacao = VINCULADO if aplicar else VINCULAVEL
        resultado.codfornec_encontrado = alvo['codfornec']
        resultado.fornecedor_encontrado = alvo['fornecedor']
        resultado.cnpj_vinculado = alvo['cgc']
        resultado.mensagem = (
            f'{"Vinculado" if aplicar else "Vínculo a criar"}: fornecedor '
            f'{alvo["codfornec"]} — {alvo["fornecedor"]} (CNPJ '
            f'{formatar_cnpj(cnpj)}), porque {motivo_atual}.'
        )
        return _gravar(fornecedor, resultado, aplicar)

    # ---- regra 3: CNPJ da SEFAZ não está cadastrado no ERP ----------------
    resultado.situacao = AUSENTE
    complemento = ''
    if atual_ativo:
        complemento = (
            f' O fornecedor vinculado hoje ({atual["codfornec"]}) tem o CNPJ '
            f'{formatar_cnpj(atual["cgc"])}.'
        )
    elif atual:
        complemento = (
            f' O fornecedor vinculado hoje ({fornecedor.codfornec}) está '
            'excluído no Winthor.'
        )
    else:
        complemento = (
            f' O fornecedor vinculado hoje ({fornecedor.codfornec}) não existe '
            'no Winthor.'
        )
    resultado.mensagem = (
        f'CNPJ {formatar_cnpj(cnpj)} não cadastrado no Winthor: cadastre o '
        f'fornecedor com este CNPJ no Oracle (ou confira o CNPJ da SEFAZ '
        f'desta UF).{complemento} Vínculo não alterado.'
    )
    return _gravar(fornecedor, resultado, aplicar)


def _gravar(fornecedor: FornecedorUF, resultado: ResultadoUF, aplicar: bool) -> ResultadoUF:
    """Persiste o resultado da conferência na linha da UF (só em ``aplicar``)."""
    if not aplicar:
        return resultado
    fornecedor.cnpj_vinculado = resultado.cnpj_vinculado or None
    fornecedor.cnpj_situacao = resultado.situacao
    fornecedor.cnpj_verificado_em = datetime.now()
    # Fornecedor do ERP com o CNPJ da SEFAZ: guardado só quando o achado é
    # ÚNICO, porque é ele que o botão "Usar este" aplica. Com 0 ou vários
    # candidatos não há o que aplicar sem adivinhar.
    unico = resultado.candidatos if len(resultado.candidatos) == 1 else []
    if unico:
        fornecedor.cnpj_codfornec_winthor = unico[0]['codfornec']
        fornecedor.cnpj_fornecedor_winthor = (unico[0]['fornecedor'] or '')[:200]
    else:
        fornecedor.cnpj_codfornec_winthor = None
        fornecedor.cnpj_fornecedor_winthor = None
    return resultado


# ---------------------------------------------------------------------------
# Catálogo dos CNPJs da SEFAZ (onde corrigir um CNPJ)
# ---------------------------------------------------------------------------
def catalogo_cnpjs() -> dict:
    """Catálogo UF → CNPJ da SEFAZ em uso (só dígitos, UF maiúscula).

    É a função geral para consultar o catálogo: a fonte dos valores é
    ``Config.CNPJ_SEFAZ_UF`` (default no CÓDIGO — o deploy preserva o
    ``config.toml`` do servidor — com a seção opcional ``[sefaz_cnpj_uf]``
    por cima).

    O catálogo é o DEFAULT: o valor que vale para cada UF é
    ``FornecedorUF.cnpj_sefaz``, editável na tela de cadastro (a tela vence
    o código, do mesmo jeito que vence o ``config.toml``).
    """
    return {
        str(uf).strip().upper(): limpar_cnpj(cnpj)
        for uf, cnpj in (Config.CNPJ_SEFAZ_UF or {}).items()
        if limpar_cnpj(cnpj)
    }


def aplicar_catalogo_cnpjs(forcar: bool = False, commit: bool = True) -> list[tuple]:
    """Aplica o catálogo do código às UFs já cadastradas.

    Serve para quando o catálogo muda no código e as linhas do banco já
    existem (o seed só preenche campo vazio, para não desfazer o que o
    usuário editou na tela).

    Args:
        forcar: ``False`` (padrão) preenche apenas UF sem CNPJ; ``True``
            sobrescreve também o valor já gravado — usar depois de corrigir
            um CNPJ no catálogo (ex.: MA/MT em 23/11/2026), ciente de que
            apaga eventual correção feita à mão na tela. Só escreve nas UFs
            em que o valor do catálogo DIFERE do gravado.
        commit: se ``False``, apenas marca a sessão (quem chamou commita).

    Returns:
        Lista de ``(uf, cnpj_anterior, cnpj_novo)`` das linhas alteradas.
    """
    alteracoes = []
    for uf, cnpj in sorted(catalogo_cnpjs().items()):
        fornecedor = FornecedorUF.query.filter_by(uf=uf).first()
        if fornecedor is None:
            continue
        anterior = limpar_cnpj(fornecedor.cnpj_sefaz)
        if anterior == cnpj:
            continue
        if anterior and not forcar:
            continue
        fornecedor.cnpj_sefaz = cnpj
        # CNPJ novo = conferência anterior não vale mais.
        fornecedor.limpar_conferencia()
        alteracoes.append((uf, anterior, cnpj))
        logger.info(
            'Catálogo de CNPJ da SEFAZ: %s %s -> %s', uf, anterior or '(vazio)', cnpj
        )
    if commit:
        db.session.commit()
    return alteracoes


# Impressão do catálogo já aplicado (em configuracoes_sistema). Enquanto ela
# não muda, o catálogo é só DEFAULT (UF sem CNPJ); quando muda, o catálogo
# novo é a decisão mais recente e realinha o que estiver gravado.
CHAVE_IMPRESSAO_CATALOGO = 'sefaz_cnpj_uf_impressao'


def impressao_catalogo() -> str:
    """Hash estável do catálogo em uso (detecta mudança no código)."""
    dados = json.dumps(catalogo_cnpjs(), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(dados.encode('utf-8')).hexdigest()[:16]


def _registrar_impressao(impressao: str) -> None:
    """Grava a impressão do catálogo sem commitar (quem chamou commita)."""
    registro = ConfiguracaoSistema.query.filter_by(
        chave=CHAVE_IMPRESSAO_CATALOGO).first()
    if registro is None:
        db.session.add(ConfiguracaoSistema(
            chave=CHAVE_IMPRESSAO_CATALOGO,
            valor=impressao,
            descricao='Impressão do catálogo de CNPJ da SEFAZ já aplicado',
        ))
    else:
        registro.valor = impressao


def marcar_catalogo_aplicado(commit: bool = True) -> None:
    """Registra a impressão do catálogo em uso.

    Chamado pelo script ``--aplicar-catalogo``: depois de aplicar à mão, a
    próxima subida não precisa reaplicar (o catálogo "já foi visto").
    """
    _registrar_impressao(impressao_catalogo())
    if commit:
        db.session.commit()


def sincronizar_catalogo_no_startup(commit: bool = False) -> list[tuple]:
    """Aplica o catálogo na subida, realinhando quando ele mudou.

    O seed só preenche UF sem CNPJ — de propósito, para não desfazer o que o
    usuário editou na tela. O efeito colateral apareceu no primeiro deploy:
    a lista de MA/MT foi corrigida no código, mas as linhas já gravadas (com
    os CNPJs antigos, da lista da internet) continuaram erradas e a tela
    seguiu pedindo para "cadastrar no Winthor" um CNPJ que já existia.

    Solução: guardar uma impressão do catálogo em ``configuracoes_sistema``.
    - catálogo igual ao da última subida → só preenche UF SEM CNPJ (o valor
      editado na tela manda);
    - catálogo MUDOU → aplica com força (só nas UFs em que o catálogo difere
      do gravado) e regrava a impressão.

    Args:
        commit: ``False`` (padrão) deixa o commit para o chamador (o seed).

    Returns:
        Lista de ``(uf, cnpj_anterior, cnpj_novo)`` das linhas alteradas.
    """
    atual = impressao_catalogo()
    anterior = ConfiguracaoSistema.get_valor(CHAVE_IMPRESSAO_CATALOGO)
    mudou = anterior != atual

    alteracoes = aplicar_catalogo_cnpjs(forcar=mudou, commit=False)
    if mudou:
        _registrar_impressao(atual)
        if alteracoes:
            logger.info(
                'Catálogo de CNPJ da SEFAZ mudou (%s -> %s): %d UF(s) '
                'realinhada(s).', anterior or 'sem impressão', atual, len(alteracoes))
    if commit:
        db.session.commit()
    return alteracoes


# ---------------------------------------------------------------------------
# "Usar este" — aplicar o fornecedor que o ERP tem para o CNPJ da SEFAZ
# ---------------------------------------------------------------------------
def aplicar_fornecedor_do_cnpj(
    fornecedor: FornecedorUF,
    consulta: ConsultaWinthorFornecedor | None = None,
) -> ResultadoUF:
    """Vincula a UF ao fornecedor do ERP que tem o CNPJ da SEFAZ.

    É a ação do botão **Usar este** (e do que o usuário pediu como "vincular
    o código que está no Winthor"): só age quando o CNPJ da SEFAZ está em
    EXATAMENTE UM cadastro ativo do ERP — a escolha é do usuário, mas o alvo
    continua vindo da consulta de leitura, nunca do formulário.

    Depois de vincular, reavalia a situação da UF (o badge deve virar ``OK``)
    e commita.

    Returns:
        O ``ResultadoUF`` da reavaliação (``vinculou`` diz se mudou algo).
    """
    propria = consulta is None
    if propria:
        consulta = ConsultaWinthorFornecedor()
        consulta.abrir()
    try:
        cnpj = limpar_cnpj(fornecedor.cnpj_sefaz)
        resultado = ResultadoUF(
            uf=fornecedor.uf,
            cnpj_sefaz=cnpj,
            codfornec_atual=fornecedor.codfornec,
            fornecedor_atual=fornecedor.fornecedor or '',
        )

        if not cnpj:
            resultado.situacao = SEM_CNPJ
            resultado.mensagem = (
                'Sem CNPJ da SEFAZ cadastrado: informe o CNPJ desta UF antes '
                'de vincular pelo Winthor.'
            )
            return resultado
        if not cnpj_valido(cnpj):
            resultado.situacao = INVALIDO
            resultado.mensagem = (
                f'CNPJ {formatar_cnpj(cnpj)} inválido (dígito verificador não '
                'confere) — corrija o CNPJ da SEFAZ desta UF.'
            )
            return resultado

        ativos = [c for c in consulta.por_cnpj(cnpj) if not c['excluido']]
        if not ativos:
            resultado.situacao = AUSENTE
            resultado.mensagem = (
                f'Nenhum fornecedor com o CNPJ {formatar_cnpj(cnpj)} no '
                'Winthor — não há o que vincular. Cadastre o fornecedor no '
                'ERP (ou confira o CNPJ da SEFAZ desta UF).'
            )
            return resultado
        if len(ativos) > 1:
            codigos = ', '.join(str(c['codfornec']) for c in ativos)
            resultado.situacao = AMBIGUO
            resultado.mensagem = (
                f'O CNPJ {formatar_cnpj(cnpj)} está em {len(ativos)} cadastros '
                f'do Winthor ({codigos}): escolha o fornecedor correto no '
                'cadastro desta UF — o sistema não adivinha.'
            )
            return resultado

        alvo = ativos[0]
        codigo_anterior = fornecedor.codfornec
        nome_anterior = fornecedor.fornecedor
        fornecedor.codfornec = alvo['codfornec']
        fornecedor.fornecedor = (alvo['fornecedor'] or fornecedor.fornecedor)[:200]
        mensagem = (
            f'Vínculo aplicado: fornecedor {alvo["codfornec"]} — '
            f'{alvo["fornecedor"]} (CNPJ {formatar_cnpj(cnpj)}), no lugar de '
            f'{codigo_anterior} — {nome_anterior}.'
        )

        # Reavalia com a mesma conexão: o badge tem de virar OK na hora.
        reavaliado = _conferir_uf(fornecedor, consulta, aplicar=True)
        reavaliado.vinculou = True
        reavaliado.mensagem = mensagem
        db.session.commit()
        logger.info(
            'Usar este: UF %s vinculada ao fornecedor %s (antes %s)',
            fornecedor.uf, alvo['codfornec'], codigo_anterior,
        )
        return reavaliado
    except Exception:
        db.session.rollback()
        raise
    finally:
        if propria:
            consulta.fechar()
