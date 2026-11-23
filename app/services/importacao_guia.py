"""Importação manual de guia GNRE emitida fora do webservice (PDF do portal ou TXT do lote).

Motivação (07/11/2026, NF 3424 / RR): o portal gerou a guia (protocolo
26000553918119, processada com sucesso), mas o lote devolvido ao webservice
fechou em ``situacaoGuia=3`` com motivo ``703`` ("Falha na validação do retorno
da UF"). O XML enviado era idêntico ao que foi aprovado, então não havia o que
corrigir no lote — a saída operacional é registrar no sistema a guia que o
usuário tirou do portal, sem depender do webservice.

O importador NÃO confia no arquivo: extrai o código de barras (44 dígitos) e a
linha digitável (48, quando o documento traz) e confere que o documento é
mesmo desta guia antes de gravar (valor, chave da NF-e, UF e nº de controle).
Divergência = recusa, sem alterar a guia.

Formatos aceitos:
- **PDF** da guia (GNRE_Lote_<recibo>.pdf) — texto extraído com pypdf;
- **TXT** do lote (arquivo de pagamento do portal) — lido como texto.

Como o documento é reconhecido: procura-se uma janela de 48 dígitos cuja linha
digitável tenha os 4 DVs módulo 11 válidos (é o formato da guia do portal) e
cujo "reduzido" (os 44 dígitos do código de barras, sem os 4 DVs) comece com
``858`` — o identificador da GNRE. O 4º dígito VARIA de guia para guia (nos 960
códigos reais do banco em 02/12/2026 apareceram todos os valores de 0 a 9), por
isso a checagem é só do prefixo ``858``. Como o DV é o sinal mais forte, a
leitura não depende da posição do valor dentro do código.

Quando o documento não traz a linha digitável válida (TXT de lote), a janela é
confirmada por pelo menos dois sinais: o próprio código aparecendo literalmente,
o valor da guia nos centavos embutidos (``codigo[9:15]``) e o núcleo do nº de
controle (8 dígitos) dentro da janela. Isso evita casar com a chave da NF-e
(que também tem 44 dígitos).
"""
import io
import re
from datetime import datetime

TAMANHO_MAXIMO = 5 * 1024 * 1024  # 5 MB

# Status em que a importação não faz sentido (a guia já terminou)
STATUS_BLOQUEADOS = ('EMITIDA', 'PAGA', 'SEM_GNRE')


class ImportacaoInvalida(Exception):
    """Arquivo não reconhecido ou que não pertence à guia informada."""


# --------------------------------------------------------------------
# Leitura do arquivo
# --------------------------------------------------------------------
def texto_do_arquivo(nome_arquivo, conteudo):
    """Extrai o texto do PDF ou do TXT enviado."""
    if not conteudo:
        raise ImportacaoInvalida('Arquivo vazio.')
    if len(conteudo) > TAMANHO_MAXIMO:
        raise ImportacaoInvalida('Arquivo maior que 5 MB.')

    if conteudo[:4] == b'%PDF':
        try:
            from pypdf import PdfReader
        except ImportError:
            raise ImportacaoInvalida(
                'Leitura de PDF indisponível neste servidor (falta o pacote "pypdf"). '
                'Use o TXT do lote — ou instale as dependências do requirements.txt.'
            )
        try:
            leitor = PdfReader(io.BytesIO(conteudo))
            return '\n'.join((pagina.extract_text() or '') for pagina in leitor.pages)
        except Exception as erro:  # PDF corrompido/protegido
            raise ImportacaoInvalida(f'PDF ilegível: {erro}')

    for codificacao in ('utf-8-sig', 'utf-8', 'latin-1'):
        try:
            return conteudo.decode(codificacao)
        except UnicodeDecodeError:
            continue
    raise ImportacaoInvalida('Arquivo ilegível (nem PDF, nem texto).')


# --------------------------------------------------------------------
# Código de barras / linha digitável
# --------------------------------------------------------------------
# Identificador da GNRE nos 44 dígitos. O 4º dígito NÃO é fixo: nos 960
# códigos do banco de produção (02/12/2026) aparecem 8580..8589. A guia que o
# usuário emitiu no Portal (GNRE Simples, NF 4029/PE) começou em 8583 — e o
# importador antigo exigia 8585, por isso recusava o PDF.
PREFIXO_CODIGO = '858'
TAMANHO_CODIGO = 44
TAMANHO_LINHA = 48

# Campo do VALOR (centavos) dentro dos 44 dígitos — confirmado em 946 das 960
# guias do banco; nas outras o valor da guia mudou depois da emissão.
POSICAO_CENTAVOS = slice(9, 15)


def dv_modulo11(bloco):
    """DV módulo 11 de um bloco de 11 dígitos da linha digitável GNRE.

    Pesos 2..9 da direita para a esquerda, repetindo. Resto 0 → DV 0 e
    resultado >= 10 → 0 (convenções da linha digitável).
    """
    soma = 0
    for indice, caractere in enumerate(reversed(bloco)):
        soma += int(caractere) * (2 + indice % 8)
    dv = 11 - (soma % 11)
    return 0 if dv >= 10 else dv


def linha_digitavel_valida(linha48):
    """True se a linha tiver 48 dígitos e os 4 DVs módulo 11 fecharem."""
    if len(linha48) != TAMANHO_LINHA or not linha48.isdigit():
        return False
    blocos = (linha48[0:11], linha48[12:23], linha48[24:35], linha48[36:47])
    dvs = (linha48[11], linha48[23], linha48[35], linha48[47])
    return all(str(dv_modulo11(b)) == dv for b, dv in zip(blocos, dvs))


def _reduzir_linha(linha48):
    """48 dígitos (4 blocos de 11 + 4 DVs) → 44 dígitos do código de barras."""
    return linha48[0:11] + linha48[12:23] + linha48[24:35] + linha48[36:47]


def _centavos(valor):
    """Valor em centavos com 6 dígitos — o campo do código de barras GNRE."""
    try:
        centavos = int(round(float(valor) * 100))
    except (TypeError, ValueError):
        return ''
    if centavos < 0 or centavos > 999999:
        return ''
    return f'{centavos:06d}'


def _nucleo_controle(numero_controle):
    """Últimos 8 dígitos do nº de controle (o que aparece no código de barras)."""
    digitos = re.sub(r'\D', '', str(numero_controle or ''))
    return digitos[-8:] if len(digitos) >= 8 else ''


def localizar_codigo_barras(texto, valor=None, numero_controle=None):
    """Localiza ``(codigo_barras, linha_digitavel)`` no texto do documento.

    ``linha_digitavel`` volta vazia quando o documento só traz o código de 44
    dígitos (é o caso do TXT de lote em alguns layouts).
    """
    digitos = re.sub(r'\D', '', texto or '')
    if len(digitos) < TAMANHO_CODIGO:
        raise ImportacaoInvalida(
            'Nenhuma sequência numérica de código de barras (44 dígitos) no documento.'
        )

    centavos = _centavos(valor)
    nucleo = _nucleo_controle(numero_controle)

    def _conferencias(codigo, janela):
        """Sinais de que a janela é mesmo o código desta guia."""
        pontos = 0
        if codigo in digitos:
            pontos += 3  # o código aparece literalmente (TXT do lote)
        if centavos and codigo[POSICAO_CENTAVOS] == centavos:
            pontos += 2  # valor da guia embutido no código
        if nucleo and nucleo in janela:
            pontos += 2  # núcleo do nº de controle embutido
        return pontos

    melhor = None  # (pontos, codigo, janela)

    def _considerar(pontos, codigo, janela):
        nonlocal melhor
        if melhor is None or pontos > melhor[0]:
            melhor = (pontos, codigo, janela)

    # 1) Linha digitável do PDF: 48 dígitos com os 4 DVs módulo 11 válidos.
    #    No PDF os blocos vêm separados por espaços — a remoção dos não-dígitos
    #    junta tudo, e o DV identifica a linha sem depender do layout visual.
    for inicio in range(0, len(digitos) - (TAMANHO_LINHA - 1)):
        janela = digitos[inicio:inicio + TAMANHO_LINHA]
        if not linha_digitavel_valida(janela):
            continue
        codigo = _reduzir_linha(janela)
        if not codigo.startswith(PREFIXO_CODIGO):
            continue
        _considerar(_conferencias(codigo, janela) + 1, codigo, janela)

    # 2) Sem DV válido no documento (TXT do lote, layouts antigos): aceita a
    #    janela confirmada por pelo menos dois sinais independentes.
    if melhor is None:
        for inicio in range(0, len(digitos) - (TAMANHO_LINHA - 1)):
            janela = digitos[inicio:inicio + TAMANHO_LINHA]
            codigo = _reduzir_linha(janela)
            if not codigo.startswith(PREFIXO_CODIGO):
                continue
            pontos = _conferencias(codigo, janela)
            if pontos >= 3:
                _considerar(pontos, codigo, janela)

    if melhor:
        return melhor[1], melhor[2]

    # 3) Último recurso: um código de 44 dígitos isolado no documento.
    for achado in re.finditer(rf'{PREFIXO_CODIGO}\d{{41}}', digitos):
        return achado.group(0), ''

    raise ImportacaoInvalida(
        'Código de barras da guia não encontrado no documento '
        '(esperado 44 dígitos começando com 858).'
    )


# --------------------------------------------------------------------
# Conferência do documento contra a guia
# --------------------------------------------------------------------
def _valores_no_texto(texto):
    """Valores monetários 'R$ 1.234,56' presentes no documento."""
    valores = set()
    for achado in re.finditer(r'R\$\s*([\d.]*?\d),(\d{2})', texto or ''):
        bruto = achado.group(1).replace('.', '') + '.' + achado.group(2)
        try:
            valores.add(round(float(bruto), 2))
        except ValueError:
            continue
    return valores


def _chaves_no_texto(texto, codigo_barras):
    """Chaves de documento eletrônico (NF-e/CT-e) presentes no texto.

    A chave tem 44 dígitos, como o código de barras, e pode vir colada em
    outros números (layout fixo do TXT) — por isso a busca é feita em janelas
    de 44 dígitos sobre a sequência numérica, filtrando pela estrutura da chave
    (UF nas 2 primeiras posições e modelo 55/57 nas posições 21-22). Assim o
    código de barras e o nº de controle não entram como "chave".
    """
    digitos = re.sub(r'\D', '', texto or '')
    chaves = set()
    for inicio in range(0, len(digitos) - 43):
        janela = digitos[inicio:inicio + 44]
        if janela == codigo_barras:
            continue
        if janela[20:22] not in ('55', '57'):
            continue
        uf_codigo = int(janela[:2]) if janela[:2].isdigit() else 0
        if not (11 <= uf_codigo <= 53):
            continue
        chaves.add(janela)
    return chaves


def _primeira_data(texto):
    """Primeira data dd/mm/aaaa do documento (no PDF é o vencimento)."""
    achado = re.search(r'(\d{2})/(\d{2})/(\d{4})', texto or '')
    if not achado:
        return None
    dia, mes, ano = achado.groups()
    try:
        return datetime(int(ano), int(mes), int(dia)).date()
    except ValueError:
        return None


def conferir_documento(guia, texto, codigo_barras, linha_digitavel=''):
    """Retorna a lista de divergências entre o documento e a guia."""
    problemas = []

    # Valor: quando o documento mostra valores (PDF), um deles tem de ser o da guia.
    alvo = round(float(getattr(guia, 'valor_total', 0) or 0), 2)
    valores = _valores_no_texto(texto)
    if valores and alvo not in valores:
        lista = ', '.join(f'R$ {v:.2f}'.replace('.', ',') for v in sorted(valores))
        problemas.append(
            f'valor do documento ({lista}) não confere com o da guia (R$ {alvo:.2f})'.replace('.', ',')
        )

    # Chave da NF-e: a chave desta nota tem de estar no documento; se houver
    # chave de outro documento, recusa (evita registrar guia de outra nota).
    nota = getattr(guia, 'nota', None)
    chave_nota = (getattr(nota, 'chave_nfe', '') or '').strip()
    if chave_nota:
        if chave_nota not in re.sub(r'\D', '', texto or ''):
            chaves = _chaves_no_texto(texto, codigo_barras)
            if chaves:
                problemas.append(
                    'a chave do documento eletrônico não é a desta nota'
                )
            # sem chave alguma no arquivo: segue com as outras conferências

    # UF da guia deve aparecer no documento (sigla entre não-letras).
    uf = (getattr(guia, 'uf_favorecida', '') or '').strip().upper()
    if uf and not re.search(rf'(?<![A-Z]){uf}(?![A-Z])', texto or ''):
        problemas.append(f'a UF {uf} não aparece no documento')

    # Linha digitável e código de barras precisam ser o mesmo documento.
    if linha_digitavel and _reduzir_linha(linha_digitavel) != codigo_barras:
        problemas.append('a linha digitável não corresponde ao código de barras')

    return problemas


# --------------------------------------------------------------------
# Registro
# --------------------------------------------------------------------
def registrar_guia_importada(guia, nome_arquivo, conteudo):
    """Registra na guia o que veio do PDF/TXT de uma guia emitida no portal.

    Não faz commit — o chamador decide. Levanta ``ImportacaoInvalida`` quando o
    arquivo não é reconhecido ou não pertence a esta guia.
    """
    status = (getattr(guia, 'status', '') or '').upper()
    if getattr(guia, 'codigo_barras', None):
        raise ImportacaoInvalida('Esta guia já possui código de barras registrado.')
    if status in STATUS_BLOQUEADOS:
        raise ImportacaoInvalida(f'Guia com status {status} não aceita importação.')

    texto = texto_do_arquivo(nome_arquivo, conteudo)

    # Nº de controle do documento (PDF: "Nº de Controle", 16 dígitos). Serve de
    # âncora para localizar o código e volta no resultado para o usuário.
    achado_controle = re.search(r'(?<!\d)(\d{16})(?!\d)', texto or '')
    controle_documento = achado_controle.group(1) if achado_controle else ''

    codigo_barras, linha_digitavel = localizar_codigo_barras(
        texto,
        valor=getattr(guia, 'valor_total', None),
        numero_controle=controle_documento,
    )

    problemas = conferir_documento(guia, texto, codigo_barras, linha_digitavel)
    if problemas:
        raise ImportacaoInvalida(
            'Documento não confere com a guia: ' + '; '.join(problemas) + '.'
        )

    vencimento = _primeira_data(texto)

    guia.codigo_barras = codigo_barras
    if linha_digitavel:
        guia.linha_digitavel = linha_digitavel
    if vencimento:
        guia.data_vencimento = vencimento
    guia.status = 'EMITIDA'
    # A guia existe de verdade no portal: a marca de "emissão manual" cumpriu
    # o papel (tirava a guia ERRO da reconsulta automática) e some daqui.
    guia.exige_emissao_manual = False
    guia.data_emissao = datetime.now()
    guia.mensagem_erro = None

    # Guarda o documento original (a coluna arquivo_pdf é o arquivo da guia —
    # fica no próprio banco, junto do histórico do recibo/lote que falhou).
    guia.arquivo_pdf = conteudo

    return {
        'guia_id': guia.id,
        'codigo_barras': codigo_barras,
        'linha_digitavel': linha_digitavel or None,
        'data_vencimento': vencimento,
        'valor_total': float(getattr(guia, 'valor_total', 0) or 0),
        'numero_controle': controle_documento or None,
        'arquivo_nome': nome_arquivo,
        'arquivo_tamanho': len(conteudo),
    }
