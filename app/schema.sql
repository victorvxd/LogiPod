-- Esquema do banco (SQLite). Idempotente: pode ser executado a cada inicialização.
-- Datas/horas são guardadas em UTC (ISO 8601); a data do embarque é local (AAAA-MM-DD).
-- Bancos criados em versões anteriores recebem as colunas novas em db.py (migração).

CREATE TABLE IF NOT EXISTS motorista (
    id          INTEGER PRIMARY KEY,
    usuario     TEXT NOT NULL UNIQUE COLLATE NOCASE,
    nome        TEXT NOT NULL,
    senha_hash  TEXT NOT NULL,
    ativo       INTEGER NOT NULL DEFAULT 1,
    criado_em   TEXT NOT NULL
);

-- Vendedor: acompanha o andamento dos próprios pedidos (só leitura).
-- O usuário é único entre motoristas e vendedores (conferido em integracao.py).
CREATE TABLE IF NOT EXISTS vendedor (
    id          INTEGER PRIMARY KEY,
    usuario     TEXT NOT NULL UNIQUE COLLATE NOCASE,
    nome        TEXT NOT NULL,
    senha_hash  TEXT NOT NULL,
    ativo       INTEGER NOT NULL DEFAULT 1,
    criado_em   TEXT NOT NULL
);

-- Cada embarque pertence a UM motorista (nunca dois motoristas no mesmo embarque).
CREATE TABLE IF NOT EXISTS embarque (
    id            INTEGER PRIMARY KEY,
    numero        TEXT NOT NULL UNIQUE,
    data          TEXT NOT NULL,
    motorista_id  INTEGER NOT NULL REFERENCES motorista(id),
    status        TEXT NOT NULL DEFAULT 'disponivel'
                  CHECK (status IN ('disponivel', 'em_andamento', 'finalizado', 'finalizado_parcial')),
    criado_em     TEXT NOT NULL,
    iniciado_em   TEXT,
    finalizado_em TEXT,
    atualizado_em TEXT NOT NULL,
    -- Link direto do motorista (acesso sem login). O token é gerado pelo painel via API.
    link_token          TEXT,                              -- NULL = nenhum link gerado
    link_status         TEXT NOT NULL DEFAULT 'sem_link',  -- sem_link | ativo | cancelado
    link_criado_em      TEXT,
    link_aparelho_hash  TEXT,                              -- aparelho que abriu o link primeiro (hash)
    link_aparelho_em    TEXT,
    -- Rastreio em tempo real (LGPD): só envia posição depois do aceite do motorista, e só com o embarque em andamento.
    rastreio_consentido_em TEXT,
    -- Rota: 'gestor' (definida no painel; o motorista não muda) ou 'motorista' (calculada no app).
    rota_origem         TEXT,
    rota_polilinha      TEXT,                              -- trajeto desenhado (polyline codificada do Google)
    rota_distancia_m    INTEGER,
    rota_duracao_s      INTEGER,
    rota_calculada_em   TEXT
);
CREATE INDEX IF NOT EXISTS ix_embarque_motorista ON embarque (motorista_id, status);
CREATE INDEX IF NOT EXISTS ix_embarque_atualizado ON embarque (atualizado_em);

-- Dados do pedido (vêm do sistema da empresa) e o PDF da nota fiscal.
-- Um pedido existe no app desde que o sistema da empresa o envia (status "despachado"),
-- mesmo antes de entrar em um embarque.
CREATE TABLE IF NOT EXISTS pedido (
    id               INTEGER PRIMARY KEY,
    numero           TEXT NOT NULL UNIQUE,
    controle         TEXT NOT NULL DEFAULT '',
    cliente_codigo   TEXT NOT NULL DEFAULT '',
    razao_social     TEXT NOT NULL DEFAULT '',
    telefone         TEXT NOT NULL DEFAULT '',
    endereco         TEXT NOT NULL DEFAULT '',
    cidade           TEXT NOT NULL DEFAULT '',
    bairro           TEXT NOT NULL DEFAULT '',
    ponto_referencia TEXT NOT NULL DEFAULT '',
    cep              TEXT NOT NULL DEFAULT '',
    lat              REAL,      -- coordenadas do cliente (vêm do painel ou são descobertas pelo mapa do motorista)
    lng              REAL,
    vendedor_id      INTEGER REFERENCES vendedor(id),
    criado_em        TEXT NOT NULL DEFAULT '',
    nf_arquivo       TEXT    -- caminho relativo a DATA_DIR
);

-- Mercadorias faturadas no pedido (conferidas pelo motorista na entrega).
CREATE TABLE IF NOT EXISTS pedido_mercadoria (
    id         INTEGER PRIMARY KEY,
    pedido_id  INTEGER NOT NULL REFERENCES pedido(id) ON DELETE CASCADE,
    ordem      INTEGER NOT NULL DEFAULT 0,
    descricao  TEXT NOT NULL,
    unidade    TEXT NOT NULL DEFAULT '',
    quantidade REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_mercadoria_pedido ON pedido_mercadoria (pedido_id);

-- Participação de um pedido em um embarque. O mesmo pedido pode aparecer em
-- embarques diferentes (pendências); o status é POR embarque.
CREATE TABLE IF NOT EXISTS item_embarque (
    id                  INTEGER PRIMARY KEY,
    embarque_id         INTEGER NOT NULL REFERENCES embarque(id) ON DELETE CASCADE,
    pedido_id           INTEGER NOT NULL REFERENCES pedido(id),
    ordem               INTEGER NOT NULL DEFAULT 0,
    status              TEXT NOT NULL DEFAULT 'aberto' CHECK (status IN ('aberto', 'entregue')),
    entregue_em         TEXT,
    recebedor_nome      TEXT NOT NULL DEFAULT '',
    recebedor_funcao    TEXT NOT NULL DEFAULT '',
    recebedor_documento TEXT NOT NULL DEFAULT '',
    foto_canhoto_arquivo TEXT,
    parada              INTEGER,            -- posição na rota (1 = primeira entrega); NULL = sem rota definida
    UNIQUE (embarque_id, pedido_id)
);
CREATE INDEX IF NOT EXISTS ix_item_pedido ON item_embarque (pedido_id);

-- Conferência: o motorista marca cada mercadoria do pedido como OK ou PROBLEMA.
CREATE TABLE IF NOT EXISTS conferencia (
    id            INTEGER PRIMARY KEY,
    item_id       INTEGER NOT NULL REFERENCES item_embarque(id) ON DELETE CASCADE,
    mercadoria_id INTEGER NOT NULL REFERENCES pedido_mercadoria(id) ON DELETE CASCADE,
    resultado     TEXT NOT NULL CHECK (resultado IN ('ok', 'problema')),
    tipos         TEXT NOT NULL DEFAULT '',   -- códigos separados por vírgula (só em problema)
    detalhe       TEXT NOT NULL DEFAULT '',
    atualizado_em TEXT NOT NULL,
    UNIQUE (item_id, mercadoria_id)
);

-- Botão "relatar problema": independente do status da entrega e da conferência.
CREATE TABLE IF NOT EXISTS reporte (
    id         INTEGER PRIMARY KEY,
    item_id    INTEGER NOT NULL REFERENCES item_embarque(id) ON DELETE CASCADE,
    tipos      TEXT NOT NULL DEFAULT '',     -- códigos separados por vírgula
    texto      TEXT NOT NULL DEFAULT '',     -- detalhe opcional
    criado_em  TEXT NOT NULL,
    client_id  TEXT,                         -- identificador gerado no celular (evita duplicar no reenvio)
    recebido_em TEXT                         -- quando o servidor recebeu (pode ser bem depois de criado_em, se estava sem sinal)
);
CREATE INDEX IF NOT EXISTS ix_reporte_item ON reporte (item_id);

-- Posição do motorista durante o embarque (rastreio). Uma linha por ponto enviado pelo celular.
CREATE TABLE IF NOT EXISTS posicao (
    id           INTEGER PRIMARY KEY,
    embarque_id  INTEGER NOT NULL REFERENCES embarque(id) ON DELETE CASCADE,
    lat          REAL NOT NULL,
    lng          REAL NOT NULL,
    precisao     REAL,                       -- metros
    velocidade   REAL,                       -- m/s
    rumo         REAL,                       -- graus
    registrado_em TEXT NOT NULL,             -- hora no celular (validada)
    recebido_em  TEXT NOT NULL,              -- hora no servidor
    UNIQUE (embarque_id, registrado_em)
);
CREATE INDEX IF NOT EXISTS ix_posicao_embarque ON posicao (embarque_id, id);
