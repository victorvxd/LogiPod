# API para o painel (Next.js) — resumo completo

Base: `https://SEU-DOMINIO/api/v1` · Cabeçalho em **todas** as chamadas: `Authorization: Bearer <DELIVERY_API_TOKEN>`.
O token fica **só no servidor do painel** (chame a API a partir das rotas/Server Actions do Next.js, nunca do navegador).
Erros vêm como `{"erro": "texto", "codigo": "..."}` com o status HTTP adequado.

## Cadastros e embarques
| Rota | Função |
|---|---|
| `GET /ping` | Testa token e conexão |
| `PUT /motoristas/<usuario>` | `{nome, senha?, ativo}` — motorista que usa só o link **não precisa de senha** |
| `PUT /vendedores/<usuario>` | `{nome, senha, ativo}` |
| `PUT /pedidos/<numero>` | Pedido avulso (despachado). Campos: `controle, cliente_codigo, razao_social, telefone, endereco, cidade, bairro, ponto_referencia, cep ("00000-000"), lat, lng, vendedor, itens[{descricao, unidade, quantidade}]` |
| `PUT /embarques/<numero>` | `{data, motorista, pedidos[...], remover_ausentes}`. Embarque **novo já volta com `link`** |
| `PUT /pedidos/<numero>/documentos/nf` | Corpo = bytes do PDF da nota fiscal (boleto não existe mais) |

`lat`/`lng` são opcionais: se o painel já tem as coordenadas do cliente, envie. Sem elas, o celular do motorista descobre pelo CEP/endereço (Google) e guarda.

## Link do motorista (sem login)
| Rota | Função |
|---|---|
| `GET /embarques/<n>/link` | Situação: `status` (`ativo`/`cancelado`/`sem_link`), `aparelho_vinculado`, `url` (só se ativo) |
| `POST /embarques/<n>/link` | Gera (ou devolve o mesmo) link. `{"regenerar": true}` troca o endereço |
| `DELETE /embarques/<n>/link` | Cancela |
| `POST /embarques/<n>/link/reativar` | Reativa o link cancelado |
| `POST /embarques/<n>/link/liberar-aparelho` | Solta o aparelho vinculado (mesmo link, outro celular) |

O link vale até o embarque ser finalizado ou cancelado, e fica preso ao **primeiro aparelho** que o abrir.

## Rota
| Rota | Função |
|---|---|
| `PUT /embarques/<n>/rota` | O gestor define a ordem: `{"pedidos": ["125","123","124"]}`. Quem não for citado vai para o fim. O motorista **não** consegue mudar |
| `DELETE /embarques/<n>/rota` | Remove a rota (o motorista volta a poder calcular a dele) |
| `GET /embarques/<n>/rota` | `{origem: gestor/motorista/null, empresa{lat,lng}, paradas[{parada, pedido, razao_social, endereco, cep, lat, lng, entregue}], polilinha, distancia_m, duracao_s}` |

A rota **sempre sai da empresa** e termina na última entrega. `polilinha` é o trajeto desenhado, no formato "encoded polyline" do Google (decodifique com `@googlemaps/polyline-codec` ou `google.maps.geometry.encoding.decodePath`). Quando o motorista calcula a rota no celular, `origem = "motorista"` e ela aparece aqui para o gestor.

## Tempo real (chaves do painel)
- **Ocorrências**: `GET /ocorrencias` (sem `apos`) devolve só o `cursor` atual. Depois repita `GET /ocorrencias?apos=<cursor>&aguardar=20`: a chamada fica aberta até 20 s esperando algo novo (quase tempo real, sem polling pesado). Cada ocorrência traz `embarque, pedido, razao_social, motorista, tipos[], rotulos[], texto, criado_em` (hora real, no celular) e `recebido_em` (quando chegou — ocorrências feitas sem sinal chegam depois). Guarde o novo `cursor` a cada resposta.
- **Chave "Tempo real"** (mapa ao vivo): `GET /posicoes/ao-vivo` a cada ~5–10 s → `motoristas[{embarque, motorista, posicao{lat,lng,velocidade,rumo,registrado_em}|null}]` dos embarques em andamento. `posicao: null` = o motorista ainda não aceitou ou não enviou.
- **Chave "Mostrar rota feita pelo motorista"**: `GET /embarques/<n>/trajeto?apos=<cursor>` → `pontos[]` em ordem + `cursor`. Na primeira vez sem `apos`; depois, só o que for novo. Desenhe como uma linha (polyline) no mapa.
- O rastreio só funciona com o aplicativo **aberto e a tela ligada**, em embarque *em andamento*, e depois do aceite do motorista (LGPD).

## Resultados (entregas, conferência, fotos)
`GET /resultados?desde=<ISO>&limite=100` — embarques alterados desde o instante (sempre hora do **servidor**, então ações enviadas atrasadas, feitas sem internet, também entram). Inclui `link{status, aparelho_vinculado}`. Foto do canhoto: `GET /itens/<id>/arquivos/foto-canhoto`.

## Configuração do servidor (variáveis de ambiente)
`DELIVERY_API_TOKEN`, `DELIVERY_PUBLIC_URL` (endereço público, entra nos links), `DELIVERY_COOKIE_SECURE=1`, `DELIVERY_GOOGLE_MAPS_KEY` (chave **restrita ao domínio** e com limite diário no Google Cloud), `DELIVERY_EMPRESA_NOME`, `DELIVERY_EMPRESA_ENDERECO`, `DELIVERY_EMPRESA_LAT`, `DELIVERY_EMPRESA_LNG` (ponto de partida das rotas).
