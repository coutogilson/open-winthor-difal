# WinGNRE — DIFAL e FCP

Integração entre o **ERP Winthor (Oracle)** e o **Portal Nacional GNRE** para emissão de
guias de **DIFAL** e **FCP** e lançamento automático no contas a pagar (PCLANC).

O sistema cobre o ciclo inteiro:

```
┌─────────────┐    ┌──────────────┐    ┌───────────────┐    ┌──────────────┐
│ ERP Winthor │───▶│ Sincronização│───▶│ Emissão GNRE  │───▶│ Lançamento   │
│  (Oracle)   │    │  de Notas    │    │ (Webservice)  │    │  PCLANC      │
└─────────────┘    └──────────────┘    └───────────────┘    └──────────────┘
                        │                    │                    │
                      SQLite             XML + Cert.          Contas a
                    (controle)           Digital A1/A3        Pagar Winthor
```

> ⚠️ **Aviso.** Este é um sistema fiscal: uma guia emitida é real e gera obrigação de
> pagamento. O envio ao portal nasce **bloqueado** (`autorizar_envio_producao = false`) e
> só deve ser liberado depois de validar a configuração em homologação.
>
> **Marcas.** *Winthor* é marca da TOTVS; *GNRE* é um serviço da SEFAZ/Receita. Este
> projeto não tem vínculo com nenhuma das duas — a integração é feita pelos webservices
> públicos do portal GNRE e pelas tabelas do ERP.

## Funcionalidades

- Sincronização de notas fiscais com DIFAL a partir do Oracle (somente leitura)
- Emissão de guia GNRE individual e em lote multi-documentos (`tipoGnre=1`)
- Reserva de notas **abaixo do valor mínimo** da UF, agrupadas por UF/filial/receita/mês
- UFs que não usam o portal nacional (ES, SP) seguem direto para o PCLANC
- Reconsulta de protocolo, cancelamento e verificação de pagamento
- Importação de guia emitida fora do webservice (PDF ou TXT do lote)
- Lançamento do DIFAL/FCP no contas a pagar do Winthor
- Tela operacional única (`/notas`) com notas, guias e situação do PCLANC
- Modos de operação automático/manual, com trava de segurança para produção

## Requisitos

- Python 3.11+ (testado com 3.11, 3.12 e 3.13)
- Acesso ao Oracle do Winthor (usuário de consulta)
- Certificado digital A1 ou A3 (obrigatório para assinar as guias)
- Acesso à internet para o webservice do portal GNRE

## Instalação

```bash
git clone https://github.com/coutogilson/open-winthor-difal.git
cd open-winthor-difal
python -m venv .venv
# Windows: .venv\Scripts\activate   |   Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env      # preencha Oracle, certificado e CNPJ/IE
python scripts/inicializar_banco.py
python run.py             # desenvolvimento em http://127.0.0.1:5000
```

Em produção, use um servidor WSGI (Waitress) atrás de um proxy com HTTPS:

```bash
python wsgi.py        # Waitress + ProxyFix; lê SERVE_HOST/SERVE_PORT/SERVE_THREADS
```

O `wsgi.py` aplica `ProxyFix`, que é o que faz o Flask enxergar o HTTPS
terminado no proxy (`X-Forwarded-Proto`) e manter o cookie de sessão `Secure`.
Sem ele, atrás de proxy o login entra em loop de redirect. O proxy precisa
repassar `X-Forwarded-Proto`, `X-Forwarded-For` e `X-Forwarded-Host`.

O `.env` é a fonte das credenciais e nunca deve ser versionado. A precedência de
configuração é: `.env` → `config/secrets.toml` → `config/config.toml` → padrões do código.

## Configuração mínima

| Variável | Para que serve |
|---|---|
| `ORACLE_HOST` / `ORACLE_PORT` / `ORACLE_SERVICE` | Endereço do banco Winthor |
| `ORACLE_USER` / `ORACLE_PASSWORD` | Usuário de consulta do ERP |
| `CERTIFICADO_PATH` / `CERTIFICADO_SENHA` | Certificado digital A1 (.pfx) e senha |
| `GNRE_CNPJ` / `GNRE_IE` | Contribuinte que emite a guia |
| `GNRE_AMBIENTE` | `homologacao` ou `producao` |
| `SECRET_KEY` | Chave do Flask (obrigatória em produção) |

No `config/config.toml` ajuste pelo menos:

- `[filiais] codigos` — filiais do Winthor que serão sincronizadas. **Vazio**
  (padrão) significa **todas as filiais do ERP**; a seleção feita em
  `/configuracao/filiais` tem prioridade sobre o arquivo;
- `[gnre] receita_padrao` — conta de receita do DIFAL (padrão `100102`);
- `[gnre] autorizar_envio_producao` — **deixe `false`** até validar tudo.

## Segurança

- **Nenhuma escrita no Oracle sem autorização explícita.** A camada de lançamento tem um
  guard (`autorizar_escrita`) liberado apenas por ação do usuário ou no modo automático de
  produção. Todo SQL é centralizado em `app/services/query_registry.py`, com bind variables.
- **Envio bloqueado por padrão** (`autorizar_envio_homologacao` / `autorizar_envio_producao`).
- Login com rate limit por IP, CSRF em todos os POST, cookie `HttpOnly`/`SameSite` e
  `Secure` automático quando a requisição chega por HTTPS.
- Senhas, certificado e banco ficam fora do repositório (`.gitignore`).

## Modos de operação

| Modo | Comportamento |
|---|---|
| `AUTOMATICO_PRODUCAO` | Sincroniza, emite e lança dentro da janela do scheduler |
| `AUTOMATICO_HOMOLOGACAO` | Mesmo fluxo, apontando para o portal de homologação |
| `MANUAL_*` | Nada é emitido automaticamente; a emissão é sempre por ação na tela |

O modo é gravado em `config/modo_operacao.json` (não versionado) e pode ser alterado pela
tela `/configuracao`.

## Estrutura

```
app/
  routes/       blueprints Flask (auth, dashboard, notas, guias, integracao, configuracao)
  services/     regras: sincronização Oracle, emissão GNRE, lançamento PCLANC,
                situação da nota, importação de guia, backup, scheduler
  models/       SQLAlchemy (SQLite local)
  templates/    Jinja2 + Bootstrap
  static/       CSS/JS próprios
config/         Config (código), config.toml, perfis por UF (gnre_uf/<receita>/<UF>.json)
scripts/        utilitários (inicialização, configuração das UFs, diagnóstico)
tests/          suíte de testes (unittest; rode com pytest ou unittest)
```

Os **schemas XSD oficiais** do portal (publicados pela SEFAZ) ficam em
`Manual_de_Integracao_Contribuintes_GNRE_v2.15/` e são usados para validar o XML
antes do envio. O PDF do manual **não** é redistribuído aqui — baixe-o no portal
do GNRE.

Na primeira execução a pasta `data/` (SQLite) é criada automaticamente; ela não
vem no git de propósito, para não versionar banco.

## Perfis por UF

Cada UF/receita tem um perfil em `config/gnre_uf/<receita>/<UF>.json`, gerado a partir do
retorno oficial do webservice `GnreConfigUF`:

```bash
python scripts/consultar_config_uf.py      # grava o retorno em resultados/<ambiente>/<UF>.json
python scripts/gerar_config_uf_json.py     # converte o snapshot no JSON que o serviço consome
python scripts/validar_uf_gnre.py --uf SP  # confere o perfil
```

## Testes

```bash
python -m pytest -q            # ou: python -m unittest discover -s tests
```

A suíte usa SQLite temporário e não toca no banco de desenvolvimento nem no Oracle.

## Licença

Distribuído sob a **GNU Affero General Public License v3.0** — veja [LICENSE](LICENSE).
Em resumo: você pode usar, estudar, modificar e distribuir, mas **se oferecer o sistema
modificado como serviço de rede, precisa disponibilizar o código-fonte** (seção 13 da
licença). Não há garantia de qualquer espécie.

## Contribuindo

Leia [CONTRIBUTING.md](CONTRIBUTING.md). Para relatar falha de segurança, siga
[SECURITY.md](SECURITY.md) — não abra issue pública com dados de certificado, senha ou
nota fiscal real.
