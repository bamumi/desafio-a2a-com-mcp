# A Ponte — Central de Salas

## Como rodar

Pré-requisito: Python 3.11+. Na raiz de um clone limpo:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install .
```

No Windows PowerShell, use `.\.venv\Scripts\Activate.ps1` no lugar de `source` ou execute os comandos com `.\.venv\Scripts\python.exe`.

Terminal 1 (MCP):

```bash
export REQUEST_STATE_SECRET="$(python -c 'import secrets; print(secrets.token_hex(32))')"
python servidor-mcp/main.py
```

No PowerShell, gere a chave com `$env:REQUEST_STATE_SECRET = python -c "import secrets; print(secrets.token_hex(32))"`. Para testar um reinício com a mesma chave, pare e suba novamente **nesse mesmo terminal**, sem rodar a geração de novo. Não salve a chave no Git.

Terminal 2 (A2A):

```bash
python agente/main.py
```

Terminal 3:

```bash
curl http://127.0.0.1:7300/.well-known/agent-card.json
python validador/validar.py --agente http://127.0.0.1:7300 --mcp http://127.0.0.1:7301
```

Ative o mesmo virtualenv nos três terminais. Use processos recém-iniciados para repetir o validador: a primeira rodada cria reservas. Portas e URLs são configuráveis com `MCP_PORT`, `A2A_PORT`, `MCP_URL` e `A2A_PUBLIC_URL`. Os processos escutam apenas em loopback.

Para rodar os testes de domínio, o validador oficial e a verificação extra de reinício em portas separadas:

```bash
python -B -m unittest discover -s tests -v
python -B tests/verificar_http.py
```

## Onde a ponte acontece

Em `agente/main.py`, `Task.apply` converte o `input_required` em `TASK_STATE_INPUT_REQUIRED` e guarda a chave da pergunta, as alternativas e o token opaco na própria Task. Quando chega `escolha=...`, `send` usa os argumentos originais e manda a chave da pergunta, a resposta e o mesmo `requestState` em outro `tools/call`. O ID do JSON-RPC é novo e o trace permanece o da chamada A2A original. O recurso de política é lido por HTTP antes da reserva; sua versão aparece no artifact.

## Decisões técnicas

- SDK oficial MCP Python 2.3.0, Streamable HTTP JSON e metadados por requisição. O agente usa HTTP diretamente para manter a decisão de retomar sob controle da Task, sem callback automático. Não há sessão de protocolo nem LLM.
- O `RequestStateBoundary` do SDK sela o pedido e a lista de alternativas via AES-GCM, com validade de dez minutos. A chave é obtida de `REQUEST_STATE_SECRET` (mínimo de 32 bytes em hexadecimal). Além da integridade e do vencimento, o SDK valida o vínculo com a tool e os argumentos originais. Reiniciar o MCP com a mesma chave mantém a capacidade de validar o token.
- Tasks e reservas ficam em estruturas em memória de processos distintos. Um bloqueio por Task evita duas retomadas concorrentes; o domínio trava checagem e gravação para evitar sobreposição. Agente, MCP e dados têm responsabilidades separadas; reiniciar o agente perde as Tasks e reiniciar o MCP volta às reservas iniciais, conforme o escopo do exercício.
- O MCP registra método, ID e trace no stderr, sem incluir o token. O teste adicional verifica a ordem de descoberta, reinicia o processo MCP com uma Task pendente e confirma que a retomada reutiliza o trace, não o ID RPC.

## Saída do validador

```text
trace-id desta execucao: 7631d9890039ff5a8cfd30af54ec09ab
procure esse valor no stderr do servidor MCP para conferir a propagacao do traceparent.

PASS 01 tools/list traz as tres tools
PASS 02 toda tool tem inputSchema de objeto
PASS 03 listar_salas devolve structuredContent e o mesmo JSON em texto
PASS 04 _meta sem protocolVersion devolve -32602 e HTTP 400
PASS 05 _meta sem clientCapabilities devolve -32602 e HTTP 400
PASS 06 tool inexistente e recusada, por -32602 ou por isError
PASS 07 resources/read de politica://uso devolve a politica
PASS 08 resources/read de URI inexistente devolve -32602
PASS 09 sala inexistente devolve isError com a mensagem exata
PASS 10 fora da janela devolve isError com a mensagem exata
PASS 11 duracao acima de 2h devolve isError com a mensagem exata
PASS 12 intervalo invertido devolve isError com a mensagem exata
PASS 13 conflito devolve input_required com inputRequests e requestState
PASS 14 a elicitation e form mode e oferece as alternativas na ordem certa
PASS 15 conflito sem a capability elicitation devolve -32021 e HTTP 400
PASS 16 retry com inputResponses e requestState conclui a reserva
PASS 17 requestState adulterado e rejeitado com -32602
PASS 18 argumentos adulterados no retry nao tomam efeito
PASS 19 recusa conclui sem reservar e sem isError
PASS 20 conflito sem alternativa possivel devolve isError com a mensagem exata

PASS 21 agent card responde 200 no well-known com JSON
PASS 22 o card declara a interface JSON-RPC com url e versao 1.0
PASS 23 o card declara a skill reservar-sala
PASS 24 SendMessage com sala livre conclui a Task
PASS 25 o artifact chama reserva e traz a versao da politica
PASS 26 GetTask devolve id, contextId e estado corrente
PASS 27 SendMessage com sala ocupada pausa a Task
PASS 28 a Task pausada lista as alternativas na ordem certa
PASS 29 escolha fora do enum mantem a Task pausada
PASS 30 a continuacao conclui a Task na sala escolhida
PASS 31 SendMessage em Task terminal e recusado
PASS 32 a recusa termina a Task em CANCELED
PASS 33 duas Tasks pausadas ao mesmo tempo concluem cada uma com a sua reserva
PASS 34 nenhuma resposta A2A carrega o requestState
PASS 35 sala inexistente termina a Task em FAILED com a mensagem da tool
PASS 36 o agente e deterministico: o mesmo pedido produz a mesma pausa

resumo: 36 passaram, 0 falharam, de 36 verificacoes
```
