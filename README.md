# Delivery Assistant

Aplicação web (Flask) para o **motorista** de entregas (embarque do dia, NF em PDF, conferência das mercadorias, relato de problemas, foto do canhoto assinado) e para o **vendedor** (acompanha o andamento dos próprios pedidos). Inclui um **painel de controle** (`painel/`) que liga o app ao sistema da empresa (arquivos DBF + PDFs).

> Resumo das regras de negócio e das decisões: veja `RESUMO_DO_PROJETO.md`.

## Rodando

```bash
pip install -r requirements.txt
python -m flask --app run seed-demo      # dados fictícios (motorista: lucas / lucas1234 · vendedores: marcos / marcos1234 e carla / carla1234)
python run.py                            # http://127.0.0.1:5000  (abra no celular ou no modo móvel do navegador)
```

Motorista real: `python -m flask --app run create-driver joao "João Silva"` · Vendedor: `python -m flask --app run create-vendor ana "Ana Lima"` (pedem a senha, mínimo 8 caracteres). O login é o mesmo para os dois perfis; o app identifica quem é pela senha/usuário.

### Variáveis de ambiente

| Variável | Para quê |
|---|---|
| `DELIVERY_API_TOKEN` | Token da API do painel. **Sem ele a API fica desligada.** |
| `DELIVERY_DATA_DIR` | Pasta do banco e dos arquivos (NF e fotos dos canhotos). Padrão: `instance/data`. |
| `DELIVERY_DATABASE` | Caminho do SQLite (padrão: dentro da pasta de dados). |
| `DELIVERY_SECRET_KEY` | Chave das sessões (se vazio, é criada em `instance/secret_key`). |
| `DELIVERY_COOKIE_SECURE=1` | Obrigatório em produção (HTTPS). |
| `DELIVERY_TIMEZONE` | Padrão `America/Sao_Paulo`. |
| `DELIVERY_PUBLIC_URL` | Endereço público (ex.: `https://entregas.empresa.com.br`). Entra nos links dos motoristas. |
| `DELIVERY_GOOGLE_MAPS_KEY` | Chave do Google Maps (restrita ao domínio, com limite de uso). Sem ela a tela Rota só lista as paradas. |
| `DELIVERY_EMPRESA_NOME` / `_ENDERECO` / `_LAT` / `_LNG` | Ponto de partida de todas as rotas (a empresa). |

**Importante:** link do motorista, funcionamento offline (service worker), câmera e localização **exigem HTTPS** (só `localhost` dispensa). Hospedando em um computador da empresa, use um túnel com HTTPS (ex.: Cloudflare Tunnel) e defina `DELIVERY_PUBLIC_URL` e `DELIVERY_COOKIE_SECURE=1`.

Produção: use um servidor WSGI (por exemplo `waitress-serve --call run:create_app`) atrás de HTTPS. O servidor embutido do Flask (`python run.py`) é só para desenvolvimento.

## Fluxo e regras

**Motorista**
- Embarque: `disponível → em andamento → finalizado | finalizado parcialmente`. Pedido (no embarque): `aberto → entregue`.
- No pedido: telefone do cliente (toque abre *Ligar* ou *WhatsApp*), **NF** (baixa o PDF), **Conferir pedido**, **Reportar problema**, mapa.
- **Conferir pedido**: cada mercadoria (descrição, UN, QDE) deve ser marcada **OK** (verde) ou **PROBLEMA** (vermelho). Em PROBLEMA abre um painel lateral com *Mercadoria avariada / Falta de mercadoria / Devolvido* (ao menos um) e detalhe opcional. Só avança com tudo marcado.
- **Finalizar pedido**: nome, função e documento do recebedor (opcionais) + **foto obrigatória do canhoto assinado**. Marca o pedido como `entregue` com data/hora. Não há mais assinatura na tela.
- **Reportar problema** (*Ocorrência de entrega*): tipos *Mercadoria avariada / Falta / Trocada / Outros* + detalhe opcional. É independente da conferência e **não altera o status**.
- "Finalizar embarque" com pedidos em aberto pede confirmação e fecha como *finalizado parcialmente*; os não entregues voltam em embarques futuros com a etiqueta **Pendência**.
- O motorista só enxerga os embarques atribuídos a ele.
- **Acesso por link**: ao criar o embarque, o painel recebe um link que abre direto a tela do embarque (sem login). Vale até finalizar ou cancelar e fica preso ao 1º aparelho (o gestor pode liberar). Dica: abrir no Chrome/Safari, não dentro do WhatsApp.
- **Funciona sem internet**: o app é instalável (PWA). Com o embarque aberto e internet, ele guarda as telas dos pedidos. Sem sinal, conferência, finalização (com foto) e ocorrências ficam numa fila no aparelho e são enviadas sozinhas ao voltar o sinal (com a hora real da ação; repetir o envio nunca duplica). "Iniciar embarque" e "Finalizar embarque" precisam de internet. O botão do topo mostra "Sincronizado", "N itens aguardando envio" ou "Sem internet".
- A foto do canhoto abre **direto a câmera** e é reduzida no celular antes do envio.
- **Rota**: botão no embarque. Sai da empresa e termina na última entrega. Se o gestor definiu a ordem no painel, o app desenha o caminho; senão, "Calcular rota" escolhe a ordem mais curta pelos CEPs e envia ao painel.
- **Localização**: só depois do aceite do motorista, com o app aberto e o embarque em andamento (~a cada 20 s). Alimenta o mapa em tempo real do painel.

Documentação completa da API do painel: `docs/API_PAINEL.md`.

**Vendedor** (somente leitura, só os próprios pedidos): busca por código/nome do cliente (também número/controle) e filtro de status.
- *Despachado*: pedido no sistema, ainda sem embarque. *Em trânsito*: entrou em qualquer embarque (mesmo antes de o motorista abrir). *Pendente*: ficou aberto em embarque finalizado parcialmente e não está em outro. *Entregue*: o motorista finalizou.
- Entregue → **Resumo do pedido** = cópia do pedido conferido (mercadorias com OK/Problema), com data/hora e motorista. Os reportes **não** aparecem. O card mostra um alerta se alguma mercadoria teve problema.

## Painel de controle (`painel/`)

Roda no servidor da empresa e usa a API do app (`/api/v1`, token `Bearer`).

```bash
cd painel
cp config.exemplo.json config.json        # ajuste pastas e, principalmente, os NOMES DAS TABELAS/CAMPOS DBF
export DELIVERY_API_TOKEN=...             # o mesmo token do servidor do app
python conector.py ping
python conector.py motorista lucas "Lucas" --senha "uma-senha-forte"
python conector.py vendedor marcos "Marcos" --senha "uma-senha-forte"
python conector.py enviar                 # DBF + PDFs  →  app
python conector.py resultados             # app  →  arquivos em painel/saida/ (JSON + foto do canhoto)
python conector.py sincronizar --a-cada 60
```

- Os nomes de arquivos/campos de `config.exemplo.json` são **inventados**: troque pelos reais.
- O motorista e o vendedor do DBF (em minúsculas) precisam ser *usuários* cadastrados no app.
- Tabela opcional `mercadorias` (pedido, descricao, unidade, quantidade) alimenta a conferência. Pedidos que ainda não estão em embarque são enviados como *despachados* se a tabela de pedidos tiver o campo `data`.
- PDFs da NF são procurados em `pdf_dir` pelo modelo `pdf_nf` (padrão `{pedido}_nf.pdf`). (Este conector Python é antigo; o painel atual é em Next.js.)
- O conector **não escreve nos DBF**: grava os resultados em arquivos. Escrever de volta exige o layout real.
- Reenviar é seguro (as operações são idempotentes).

### API (resumo)

| Método e rota | Função |
|---|---|
| `GET /api/v1/ping` | Testa token e conexão |
| `PUT /api/v1/motoristas/<usuario>` | Cria/atualiza motorista (`nome`, `senha`, `ativo`) |
| `PUT /api/v1/vendedores/<usuario>` | Cria/atualiza vendedor (`nome`, `senha`, `ativo`); o usuário é único entre motoristas e vendedores |
| `PUT /api/v1/pedidos/<numero>` | Pedido avulso (*despachado*): `cliente_codigo`, `telefone`, `vendedor`, `itens[]` (descricao, unidade, quantidade)… |
| `PUT /api/v1/embarques/<numero>` | Cria/atualiza embarque com pedidos (mesmos campos do pedido + `ordem`; `data`, `motorista`, `remover_ausentes`) |
| `PUT /api/v1/pedidos/<numero>/documentos/nf` | Envia o PDF da nota fiscal (corpo = bytes do PDF) |
| link, rota, ocorrências, posições, trajeto | veja `docs/API_PAINEL.md` |
| `GET /api/v1/resultados?desde=<ISO>` | Embarques alterados desde o instante informado, com itens, conferência, recebedor e reportes |
| `GET /api/v1/itens/<id>/arquivos/foto-canhoto` | Baixa a foto (JPEG) do canhoto assinado |

## Testes

```bash
python -m unittest discover -s tests -t .
```

Cobrem login/CSRF/bloqueio, isolamento entre motoristas e vendedores, conferência, foto do canhoto, reporte, finalização, pendências, status e busca do vendedor, API, migração de banco antigo, leitor de DBF e o fluxo completo empresa → app → empresa com o conector (124 testes).

## Estrutura

```
app/        aplicação (services.py = regras; views_driver.py / views_vendedor.py = telas; api.py/integracao.py = API do painel)
painel/     dbf.py (leitor de DBF), conector.py, config.exemplo.json
tests/      testes automatizados
```
