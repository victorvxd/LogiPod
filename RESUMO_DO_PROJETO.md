# Delivery Assistant — resumo para continuar em outra conversa

## 1. Objetivo
Aplicação web em Python para o **motorista** de entregas: faz login, escolhe o embarque do dia, vê os pedidos, baixa a NF, **confere as mercadorias**, reporta problemas, **fotografa o canhoto assinado** e finaliza o embarque. O **vendedor** acompanha o andamento dos próprios pedidos. Há também um **painel de controle** (programa intermediário) no servidor da empresa, que conversa com o sistema deles (arquivos **.DBF** + PDFs de NF/boleto).

O protótipo está no Canva (14 slides, exportado em `DELIVERY_ASSISTANT.pdf`). O link do Canva não pôde ser aberto (bloqueia acesso automatizado), então tudo foi lido pelo PDF.

## 2. Telas (protótipo Canva v2, 16 slides)
Motorista: Login · Home · Embarques ativos/fechados · Pedidos do embarque (alerta ⚠ se houve problema) · Pedido (telefone com Ligar/WhatsApp, NF, Conferir pedido, Reportar problema, mapa) · Conferência (tela 6) · Finalização (tela 7: recebedor + foto) · Entrega confirmada · Ocorrência de entrega (tela 8) · Pedido conferido.
Vendedor: Login (o mesmo) · "Acompanhe seus pedidos" (tela 15) · "Seus pedidos" com busca e filtro de status (tela 16) · Resumo do pedido.

## 3. Regras de negócio combinadas
- **Perfis**: motorista e vendedor, cada um com usuário/senha próprios; mesmo formulário de login, o app identifica o perfil. Usuário é único entre os dois perfis. Cadastro por comando/API (vendedores fictícios por enquanto).
- **Conferência**: cada mercadoria do pedido (descrição, UN, QDE) deve ser marcada OK ou PROBLEMA; PROBLEMA exige ao menos um tipo (avariada, falta, devolvido) e aceita detalhe. Só finaliza com tudo marcado.
- **Finalização**: recebedor (nome, função, documento — opcionais) + foto obrigatória do canhoto assinado → pedido `entregue` com data/hora.
- **Reporte** (ocorrência): tipos avariada/falta/trocada/outros + detalhe opcional; independente da conferência; não muda status; invisível ao vendedor.
- **Status para o vendedor**: despachado (no sistema, sem embarque) → em trânsito (entrou em qualquer embarque) → entregue; pendente = ficou aberto em embarque finalizado parcialmente e não está em outro.
- **Resumo do pedido** (vendedor) = cópia do pedido conferido, com data/hora e nome do motorista; card com alerta se houve problema.
- Embarques serão criados pela logística da empresa (detalhes futuros). Estrela roxa = marca do autor, só na tela de login.
- Embarque: `disponível → em andamento → finalizado | finalizado parcial`; pendência só aparece em embarque diferente do original.

## 4. Decisões técnicas (minhas)
- **Flask em vez de Django**: o `pip` não conseguiu instalar o Django (acesso ao pypi.org bloqueado no ambiente). A lógica de negócio fica em `services.py`, sem depender de Flask, para facilitar migrar para Django depois.
- SQLite (padrão), transações atômicas, datas em UTC e exibidas em America/Sao_Paulo.
- Segurança: senha com hash, proteção CSRF, limite de tentativas de login (5 → bloqueio de 5 min), cookies HttpOnly/SameSite, política de segurança de conteúdo (nada de script/estilo inline), motorista só acessa os próprios dados (404 nos demais), API do painel protegida por token (desligada se não houver token).
- A NF é um PDF baixado pelo motorista (boleto foi removido do sistema); a foto do canhoto assinado é convertida para JPEG no servidor.
- Falha ao salvar a entrega (sem sinal): a foto continua selecionada na tela para tentar de novo; o pedido só vira "entregue" quando o servidor confirma. Reenviar a mesma entrega é inofensivo.

## 5. Estrutura do projeto (`delivery_assistant/`)
```
run.py                  ponto de entrada          requirements.txt
app/
  __init__.py           cria o app, cabeçalhos de segurança, erros
  config.py db.py schema.sql timeutil.py
  services.py           REGRAS: abrir, entregar, reportar, finalizar, pendência
  documents.py          valida PDF e foto do canhoto
  auth.py               login, sessão, CSRF, bloqueio
  views_driver.py       telas do motorista (rotas)
  api.py + integracao.py  API do painel (token Bearer)
  cli.py demo.py        comandos init-db, create-driver, seed-demo
  templates/ (17 .html) static/css/app.css  static/js/ (conferir, foto, reporte)
painel/
  dbf.py                leitor de .DBF sem dependências
  conector.py           enviar / resultados / motorista / ping / sincronizar
  config.exemplo.json   mapeamento de tabelas e campos (NOMES INVENTADOS: ajustar)
tests/                  77 testes (unittest)
```

## 6. Como rodar
```
pip install -r requirements.txt
python -m flask --app run seed-demo     # dados fictícios: login lucas / lucas1234
python run.py                           # http://127.0.0.1:5000
python -m unittest discover -s tests -t .   # testes
```
Variáveis: `DELIVERY_API_TOKEN` (liga a API), `DELIVERY_DATA_DIR`, `DELIVERY_SECRET_KEY`, `DELIVERY_COOKIE_SECURE=1` (em HTTPS), 
Painel: `python painel/conector.py --config config.json enviar | resultados | sincronizar --a-cada 60`.

## 6.1 Mudanças de dezembro/2026 (outra empresa; painel em Next.js + TypeScript)
- **Boleto removido** de todo o sistema. Página de **Despesas** descartada. DIGITRANS descartado.
- **Link do motorista**: `/e/<token>` abre o embarque sem login; preso ao 1º aparelho (cookie `dispositivo`), expira ao finalizar, gestor cancela/reativa/libera aparelho. Regras em `app/acesso.py`.
- **Offline/PWA**: `static/sw.js` (telas em cache), `static/js/fila.js` (fila no IndexedDB, ações com id único, servidor idempotente), `sincronizar.js` (indicador + envio automático), foto pela câmera reduzida no celular. A hora da ação vem do celular (`feito_em`, validada), mas `embarque.atualizado_em` é sempre hora do servidor.
- **Ocorrências em tempo real** e **rastreio** (opção A, com aceite LGPD): `app/rastreio.py`, rotas `/ocorrencias`, `/posicoes/ao-vivo`, `/embarques/<n>/trajeto`.
- **Rota** (`app/rota.py`, tela `rota.html` + `rota.js`, Google Maps): ordem definida pelo gestor (`PUT /embarques/<n>/rota`) ou calculada pelo motorista (visível no painel). Sai sempre da empresa e termina na última entrega.
- API completa para o painel: `docs/API_PAINEL.md`.

## 7. Estado atual
- **Feito e testado**: tudo da seção 3, API, painel/conector (vendedor, telefone, mercadorias, despachados, foto do canhoto), migração de banco antigo.
- **124 testes automáticos passando.** Navegação completa no Chromium (390x800) sem erros de console/CSP: motorista (conferência, painel de problema, finalização com foto) e vendedor (lista, filtro, resumo).

## 8. Pendências / decisões em aberto
1. **Layout real dos DBF** (nomes de arquivos/campos): o `config.exemplo.json` usa nomes inventados. Falta também saber como identificar o motorista (hoje: valor do campo em minúsculas = usuário do app).
2. O conector **não escreve nos DBF** da empresa: grava resultados em arquivos (JSON + PDFs). Escrever de volta exige o layout real.
3. **Banco local ou nuvem**, e hospedagem com HTTPS (obrigatório em produção; o token da API e as sessões dependem disso).
4. Nome definitivo do app (depois atualizar a documentação no Claude Docs, que ainda descreve o fluxo antigo).
4b. Analisar o código do painel Next.js (o usuário vai enviar) e ajustar a API. Testar o mapa com uma chave real do Google (não foi possível aqui).
5. Como a logística criará os embarques (detalhes futuros); vendedores reais virão da integração.
6. Botão VENDEDORES na home do motorista (visto no protótipo) não foi implementado; telas de assinatura foram removidas.
7. **Fontes** do protótipo (Bebas Neue, Open Sans): usadas só se instaladas no aparelho; para embutir, copiar os .woff2 para `app/static/fonts/` e referenciar no CSS.
8. Faltam: telas de erro de login mais elaboradas, "esqueci a senha", painel administrativo (hoje cadastro via comando/API).
