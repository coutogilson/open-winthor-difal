# Contribuindo

Obrigado pelo interesse. Este projeto nasceu de uma necessidade real de operação
fiscal e é mantido nas horas vagas — respostas podem levar alguns dias.

## Antes de abrir um PR

1. Abra uma issue descrevendo o problema ou a proposta. Para mudança grande,
   combine o desenho antes de escrever o código.
2. Faça um fork, crie um branch curto (`fix/guia-duplicada`, `feat/importacao-txt`)
   e mantenha o histórico legível (commits pequenos, mensagem no imperativo).
3. Rode a suíte localmente: `python -m pytest -q` (ou
   `python -m unittest discover -s tests`). PR sem teste para regra de negócio
   nova tende a ser recusado.
4. Descreva no PR o comportamento antes/depois e como você validou. Se mexeu em
   tela, anexe um print ou descreva o teste de contrato usado.

## Regras de ouro

- **Nunca** commite `.env`, `config/secrets.toml`, certificado digital, banco
  SQLite ou log de produção.
- **Nenhuma escrita no Oracle sem autorização explícita.** O caminho de escrita é
  `app/services/lancamento_winthor.py` e passa pelo guard; não contorne.
- **SQL** só em `app/services/query_registry.py`, sempre com bind variables.
- A situação GNRE de uma nota tem uma fonte única (`app/services/situacao_gnre.py`).
  Não reimplemente a prioridade de status em SQL avulso.
- Comentário e mensagem de usuário em **português (pt-BR)**; código e nomes de
  API em inglês quando for o padrão do arquivo.
- Mudança de comportamento deve vir com teste que hoje falha e amanhã passa.

## Ambiente de desenvolvimento

```bash
python -m venv .venv
.venv\Scripts\activate        # ou: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python scripts/inicializar_banco.py
python run.py
```

Para trabalhar sem Oracle, use os testes (eles usam SQLite temporário e dublês).

## Ideias de contribuição

- Perfis de UF que ainda não estão em `config/gnre_uf/`
- Suporte à GNRE própria de ES/SP (hoje elas vão direto ao PCLANC)
- Testes de contrato das telas restantes
- Docker / docker-compose para instalação simples
- Tradução da interface (a estrutura já separa textos em templates)

## Licença dos commits

Ao enviar um PR você concorda em licenciar sua contribuição sob a AGPL-3.0,
a mesma licença do projeto.
