# Delivery Assistant — contexto para o Claude

App web (Flask + SQLite) para o motorista de entregas e o vendedor (acompanhamento) + painel de controle que liga ao sistema da empresa (arquivos .DBF e PDFs).
Leia `RESUMO_DO_PROJETO.md` (regras de negócio e decisões) e `README.md` (como rodar) antes de mudar regras.
Idioma: telas, mensagens e comentários em **português do Brasil**. O usuário é iniciante em programação: explique em linguagem simples e dê comandos prontos para o Windows (cmd).

## Comandos (Windows, com o ambiente `.venv` ativo)
- Rodar: `python run.py`  ·  dados de demonstração: `python -m flask --app run seed-demo` (motorista `lucas` / `lucas1234`; vendedores `marcos` / `marcos1234`, `carla` / `carla1234`)
- Testes: `python -m unittest discover -s tests -t .`  (devem continuar passando: 124)
- Painel: `python painel/conector.py --config painel/config.json enviar | resultados | sincronizar`

## Onde fica cada coisa
- `app/services.py`: TODAS as regras (abrir embarque, conferência, finalizar pedido com foto, reporte, finalizar embarque, pendência, status do vendedor). Sem Flask aqui.
- `app/views_driver.py` (motorista + login) · `app/views_vendedor.py` (vendedor) · `app/api.py` + `app/integracao.py`: API do painel (token Bearer)
- `app/documents.py`: valida PDF e foto do canhoto · `app/auth.py`: login, CSRF, bloqueio
- `app/templates/`, `app/static/css/app.css`, `app/static/js/` (conferir.js, foto.js, reporte.js, fila.js, sincronizar.js, rastreio.js, rota.js) e `sw.js`: visual (baseado no protótipo do Canva)
- `painel/dbf.py` (leitor de DBF) e `painel/conector.py`; `painel/config.exemplo.json` tem nomes de campos INVENTADOS

## Regras que não podem quebrar
- Motorista só vê os próprios embarques (outros → 404). Vendedor só vê os próprios pedidos e NUNCA vê reportes. Perfis não acessam telas um do outro.
- Pedido vira `entregue` só quando TODAS as mercadorias foram conferidas (OK/PROBLEMA) e o servidor salvou a foto do canhoto (obrigatória). Dados do recebedor são opcionais. Não existe mais assinatura na tela.
- Reporte NÃO altera status nem conferência. Finalizar embarque com pedidos em aberto exige confirmação → `finalizado_parcial`.
- Status do vendedor é calculado (`STATUS_VENDEDOR_SQL`): despachado / em trânsito (já está em embarque) / pendente / entregue.
- "Pendência" só aparece em embarque DIFERENTE do original, depois de um fechamento parcial.
- Segurança: a política de conteúdo (CSP) bloqueia `style=""`, `<script>` inline e `onclick=`. Use só CSS/JS em arquivos. Há um teste que verifica isso.
- Banco antigo é migrado em `db.init_db()` (colunas novas); teste em `MigracaoTests`.
- Datas em UTC no banco; exibição em America/Sao_Paulo (no Windows precisa do pacote `tzdata`).
- Ao mudar regras ou telas, rode os testes e adicione teste novo.

## Pendências conhecidas
Analisar o código do painel Next.js · hospedagem com HTTPS · nome definitivo do app (depois atualizar a documentação no Claude Docs) · testar o mapa com chave real do Google · fontes Bebas Neue/Open Sans.

## Integração com o painel (Next.js + TypeScript, já pronto; o usuário vai enviar o código para análise)
- Empresa nova (não é a do usuário). Painel ⇄ API deste app (Bearer, só no servidor do painel). Documentação: `docs/API_PAINEL.md`.
- Hospedagem por enquanto em um computador do usuário (recomendado: Cloudflare Tunnel para HTTPS, `DELIVERY_PUBLIC_URL`, backups).
- Motorista entra por **link** (`/e/<token>`, `app/acesso.py`), sem login; vendedor continua com senha.
- Offline/PWA: `sw.js`, `fila.js`, `sincronizar.js`; mudanças em telas do motorista devem manter o envio pela fila (ações com id único, servidor idempotente; `feito_em` do celular, `atualizado_em` do embarque sempre do servidor).
- Rastreio (`rastreio.py`, aceite obrigatório) e rota (`rota.py`; tela de rota usa CSP própria com nonce, só nela o Google Maps é liberado).
- Boleto e Despesas foram removidos/descartados. Ainda não testado com chave real do Google Maps.

## Possível migração para Django
O usuário quer manter aberta a opção de migrar para Django. Por isso, mantenha as regras em `services.py` e `documents.py` sem importar Flask. Se a migração acontecer, atualizar também a documentação (seções 4 e 4.4).
