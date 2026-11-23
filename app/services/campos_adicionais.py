"""Campos Adicionais (camposExtras) da GNRE por UF/receita/ambiente.

Fonte oficial atual (Manual v2.15 + GnreConfigUF):
- **Perfis JSON** em ``config/gnre_uf/<receita>/<UF>.json`` — gerados a partir
  da consulta oficial ``GnreConfigUF`` de PRODUÇÃO (fonte primária de verdade).
- **CSVs** ``CamposAdicionais_UF_GNRE_*.csv`` (fallback para homologação e
  para UFs sem perfil).

Estrutura do CSV (delimitador ``;``)::

    UF;CODIGO RECEITA;CODIGO;TITULO;TIPO;OBRIGATORIO
    RJ;100102;132;Data de Emissão;D;Sim

Tipos de campo (coluna ``TIPO``):
- ``T`` = Texto (Chave de Acesso da NFe/CTe, informações complementares...)
- ``D`` = Data (ex.: "Data de Emissão" — formato AAAA-MM-DD conforme Manual §4.3.2)
- ``N`` = Numérico

Observação: os códigos variam por AMBIENTE:
- RJ/100102: homologação = código **132**; produção = código **117**.
- PR/100102: produção = código **107** (oficial v2.15); antigo empírico 66.
- RS/100102: produção = código **74** (oficial); antigo empírico 91.
- SE/100102: produção = código **77** ("NFe ou CTe"); homologação = código
  **94** ("Chave de Acesso do **CTe**/CTe-OS"). O portal valida o MODELO do
  documento na chave: NF-e (55) no campo 94 é recusada com erro **260**
  (`Modelo do documento eletronico invalido no Campo Extra ...`). Conclusão
  prática (23/10/2026): **SE de nota NF-e não é emitível em homologação** —
  nesse canal não existe valor válido para o campo sem uma chave de CTe; a
  emissão de DIFAL de NF-e em SE deve ser feita em produção (campo 77).
- SC/100102: produção = código **84** (oficial); antigo empírico 96.
- AC/100102: produção = código **120** (oficial); antigo empírico 149.
"""
import os
import csv

from config.config import BASE_DIR

# Caminhos dos CSVs oficiais por ambiente (raiz do projeto)
CSV_HOMOLOGACAO = os.path.join(BASE_DIR, 'CamposAdicionais_UF_GNRE_Homologacao.csv')
CSV_PRODUCAO = os.path.join(BASE_DIR, 'CamposAdicionais_UF_GNRE_Producao.csv')

# Cache do CSV parseado por ambiente
_CACHE = {}


def _caminho_csv(ambiente):
    """Retorna o caminho do CSV para o ambiente."""
    if (ambiente or 'producao').lower() == 'homologacao':
        return CSV_HOMOLOGACAO
    return CSV_PRODUCAO


class CampoExtra:
    """Representa um campo adicional da GNRE (item camposExtras/campoExtra)."""

    def __init__(self, codigo, titulo, tipo, obrigatorio=False, uf=None, receita=None, ambiente=None):
        self.codigo = str(codigo)
        self.titulo = (titulo or '').strip()
        self.tipo = (tipo or 'T').strip().upper()
        self.obrigatorio = str(obrigatorio).strip().lower() in ('sim', 's', 'true', '1')
        self.uf = uf
        self.receita = receita
        self.ambiente = ambiente

    @property
    def e_chave_acesso(self):
        """True se o campo é a "Chave de Acesso da NFe/CTe" (corrige rejeição 217)."""
        return 'CHAVE DE ACESSO' in self.titulo.upper()

    def __repr__(self):
        return (
            f"CampoExtra(codigo={self.codigo}, titulo={self.titulo!r}, "
            f"tipo={self.tipo}, obrigatorio={self.obrigatorio}, "
            f"uf={self.uf}, receita={self.receita}, ambiente={self.ambiente})"
        )


def _normalizar_receita(receita):
    """Normaliza código de receita (mantém como string, completa com zeros à esquerda)."""
    receita = str(receita or '').strip()
    # CSV usa 6 dígitos; garante preenchimento com zeros à esquerda quando numérico
    if receita.isdigit() and len(receita) < 6:
        receita = receita.zfill(6)
    return receita


def carregar_campos(ambiente='producao'):
    """Carrega o CSV oficial do ambiente em uma lista de ``CampoExtra`` (com cache)."""
    ambiente = (ambiente or 'producao').lower()
    if ambiente in _CACHE:
        return _CACHE[ambiente]

    caminho = _caminho_csv(ambiente)
    campos = []
    if not os.path.exists(caminho):
        print(f"[campos_adicionais] Aviso: CSV não encontrado em {caminho}")
        _CACHE[ambiente] = campos
        return campos

    try:
        with open(caminho, 'r', encoding='utf-8-sig') as f:
            reader = csv.DictReader(f, delimiter=';')
            for row in reader:
                try:
                    uf = (row.get('UF') or '').strip().upper()
                    receita = _normalizar_receita(row.get('CODIGO RECEITA'))
                    codigo = (row.get('CODIGO') or '').strip()
                    titulo = (row.get('TITULO') or '').strip()
                    tipo = (row.get('TIPO') or 'T').strip().upper()
                    obrigatorio = (row.get('OBRIGATORIO') or 'Não').strip()
                    if uf and receita and codigo:
                        campos.append(CampoExtra(
                            codigo=codigo,
                            titulo=titulo,
                            tipo=tipo,
                            obrigatorio=obrigatorio,
                            uf=uf,
                            receita=receita,
                            ambiente=ambiente,
                        ))
                except Exception:
                    continue
    except Exception as e:
        print(f"[campos_adicionais] Erro ao ler CSV {caminho}: {e}")

    _CACHE[ambiente] = campos
    return campos


def campos_por_uf_receita(uf, receita, ambiente='producao'):
    """
    Retorna lista de ``CampoExtra`` para (UF, receita) no ambiente informado.

    Args:
        uf: sigla da UF (ex.: 'RJ').
        receita: código da receita (ex.: '100102').
        ambiente: 'homologacao' ou 'producao'.
    """
    uf = (uf or '').strip().upper()
    receita = _normalizar_receita(receita)
    return [
        c for c in carregar_campos(ambiente)
        if c.uf == uf and c.receita == receita
    ]


def campos_obrigatorios(uf, receita, ambiente='producao'):
    """
    Retorna apenas os campos OBRIGATÓRIOS para (UF, receita, ambiente).

    Prioriza o PERFIL JSON oficial (``config/gnre_uf/<receita>/<UF>.json``,
    fonte GnreConfigUF de produção — Manual v2.15) somente quando o ambiente
    é PRODUÇÃO. Em HOMOLOGAÇÃO, usa o CSV de homologação (códigos próprios
    do portal de teste — ex.: PR 66 e RJ 132 em vez de PR 107 e RJ 117),
    pois os códigos de campoExtra variam entre os canais.
    """
    # 1) Em produção: usa o perfil JSON (fonte oficial v2.15)
    if (ambiente or 'producao').lower() == 'producao':
        from app.services.gnre_uf_config import obter_campos_adicionais as _obter_campos_json
        campos_json = _obter_campos_json(uf, receita, ambiente)
        if campos_json:
            return [
                CampoExtra(
                    codigo=c.get('codigo'),
                    titulo=c.get('titulo'),
                    tipo=c.get('tipo'),
                    obrigatorio='S',
                    uf=(uf or '').strip().upper(),
                    receita=_normalizar_receita(receita),
                    ambiente=ambiente,
                )
                for c in campos_json
            ]

    # 2) Homologação (ou UF sem perfil): usa o CSV do ambiente
    return [c for c in campos_por_uf_receita(uf, receita, ambiente) if c.obrigatorio]


def tem_chave_obrigatoria(uf, receita, ambiente='producao'):
    """
    True se a (UF, receita, ambiente) exige campo extra obrigatório do tipo
    "Chave de Acesso da NFe/CTe". Quando True, o ``documentoOrigem`` deve
    ser OMITIDO no XML (a UF não usa documento de origem — corrige rejeição 217).
    """
    for campo in campos_obrigatorios(uf, receita, ambiente):
        if campo.e_chave_acesso:
            return True
    return False


def resolver_valor(campo, nota):
    """
    Resolve o valor de um ``CampoExtra`` a partir da nota fiscal.

    Tipos:
    - ``T`` (texto) → chave de acesso (``nota.chave_nfe``)
    - ``D`` (data)  → data de emissão no formato AAAA-MM-DD (Manual §4.3.2)
    - ``N`` (numérico) → valor numérico (sem formatação)
    """
    if nota is None:
        return ''

    tipo = (campo.tipo or 'T').upper()

    if tipo == 'D':
        # Manual GNRE v2.11 §4.3.2: campo adicional tipo "D" deve ser
        # no formato AAAA-MM-DD (conforme linha: 'Obs.: o tipo "D" deve
        # ser no formato: AAAA-MM-DD.').
        if nota.data_emissao:
            return nota.data_emissao.strftime('%Y-%m-%d')
        return ''

    if tipo == 'N':
        # Para campos numéricos sem fonte específica, retorna vazio
        # (quando surgir necessidade, mapear por título/código).
        return ''

    # Tipo T (texto) — chave de acesso da NFe ou do CTe/CTe-OS.
    # Decide pela TITULO do campo (mais confiável que o código, que varia
    # por UF/ambiente). Ex.:
    #   - "Chave de Acesso da NFe"             → nota.chave_nfe
    #   - "Chave de Acesso do CTe/CTe-OS"      → nota.chave_cte
    #   - "Chave de Acesso da NFe ou do CTe"   → prefere NFe (fallback CTe)
    titulo = (campo.titulo or '').upper()
    # titulo ja esta UPPER; comparar com literais UPPER (bug: 'NFe'!='NFE')
    tem_nfe = ('NFE' in titulo) or ('NF-E' in titulo)
    tem_cte = ('CTE' in titulo) or ('CT-E' in titulo)

    chave_nfe = (getattr(nota, 'chave_nfe', None) or '').strip()
    chave_cte = (getattr(nota, 'chave_cte', None) or '').strip()

    if tem_cte and not tem_nfe:
        # Campo exige SOMENTE chave de CTe/CTe-OS (ex.: SE/100102 campo 94 em
        # HOMOLOGAÇÃO — em produção o mesmo campo é o 77, "NFe ou CTe").
        # NÃO usar a chave da NF-e como fallback: o portal valida o MODELO do
        # documento na chave e responde 260 ("Modelo do documento eletronico
        # invalido no Campo Extra ... (Codigo: '94')") — NF-e é modelo 55,
        # CTe é 57. Sem chave de CTe o campo sai vazio e, se necessário, a UF
        # responde 243; não existe valor válido a inventar.
        return chave_cte
    if tem_nfe:
        return chave_nfe

    # Sem título de chave identificado — usa NFe por padrão
    return chave_nfe


def montar_campos_extras_xml(uf, receita, ambiente='producao', nota=None):
    """
    Monta o bloco XML ``<camposExtras>...</camposExtras>`` com os campos
    OBRIGATÓRIOS da (UF, receita, ambiente). Retorna string vazia se não houver campos.

    Exemplo de saída::

        <camposExtras>
            <campoExtra>
                <codigo>132</codigo>
                <valor>05/08/2026</valor>
            </campoExtra>
        </camposExtras>
    """
    campos = campos_obrigatorios(uf, receita, ambiente)
    if not campos:
        return ''

    blocos = []
    for campo in campos:
        valor = resolver_valor(campo, nota)
        if not valor:
            # Nunca mandar o bloco vazio: o portal rejeita com 243
            # ("O Campo Extra ... deve ser informado"). Deixa rastro no log
            # para o diagnóstico não depender só da resposta da UF.
            titulo = (campo.titulo or '').upper()
            so_cte = ('CTE' in titulo or 'CT-E' in titulo) and not (
                'NFE' in titulo or 'NF-E' in titulo)
            motivo = (
                ' — o campo exige chave de CTe (modelo 57) e a nota não tem '
                'chave_cte; a chave da NF-e (modelo 55) seria recusada com 260'
                if so_cte else ''
            )
            print(
                f'[campos_adicionais] AVISO: campoExtra {campo.codigo} '
                f'({campo.titulo!r}) é obrigatório em '
                f'{uf}/{receita} ({ambiente}) mas ficou SEM VALOR — omitido do XML'
                f'{motivo}.'
            )
            continue
        blocos.append(f"""<campoExtra>
            <codigo>{campo.codigo}</codigo>
            <valor>{valor}</valor>
        </campoExtra>""")

    if not blocos:
        return ''

    return '<camposExtras>\n' + '\n'.join(blocos) + '\n</camposExtras>'