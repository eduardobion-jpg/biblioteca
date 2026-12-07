"""
ETAPA 3 - Aplicacao Flask para consultar o catalogo, os leitores e os emprestimos.

Antes de executar:
    python gerar_csv.py
    python criar_banco.py

Executar:
    python app.py        (abre na primeira porta livre a partir de 5000)

Data de referencia dos atrasos: por padrao e o dia de hoje. Para fixar uma data
(demonstracoes e testes), defina a variavel BIBLIOTECA_HOJE com AAAA-MM-DD:
    PowerShell:  $env:BIBLIOTECA_HOJE = "2026-12-05"
    CMD:         set BIBLIOTECA_HOJE=2026-12-05

Rotas:
    /                      Prazos de devolucao: emprestimos em aberto e atrasados
    /livros                Catalogo (filtros: editora, titulo/autor/ISBN, so disponiveis)
    /livro/<id_livro>      Ficha do livro, autores, exemplares e historico
    /autores               Tabela autores (filtro: nome/nacionalidade)
    /autor/<id_autor>      Ficha do autor e seus livros
    /editoras              Tabela editoras (o nome leva aos livros da editora)
    /exemplares            Tabela exemplares (filtros: situacao, titulo/codigo)
    /leitores              Tabela leitores (filtro: nome/e-mail)
    /leitor/<id_leitor>    Ficha do leitor e historico de emprestimos
    /emprestimos           Tabela emprestimos (filtros: andamento, leitor, titulo)
    /emprestimo/<id>       Detalhe do emprestimo
"""
import os
import socket
import sqlite3
from collections import Counter
from datetime import date, datetime, timedelta

from flask import Flask, abort, g, render_template, request
from werkzeug.exceptions import NotFound

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "biblioteca.db")

ANDAMENTOS = ["no_prazo", "atrasado", "devolvido"]
SITUACOES = ["disponivel", "emprestado", "manutencao", "perdido"]
ROTULOS = {
    "no_prazo": "No prazo", "atrasado": "Atrasado", "devolvido": "Devolvido",
    "disponivel": "Disponível", "emprestado": "Emprestado",
    "manutencao": "Em manutenção", "perdido": "Perdido",
}

# (endpoint, secao do menu, rotulo, tabela no banco)
TABELAS = [
    ("listar_livros", "livros", "Livros", "livros"),
    ("listar_autores", "autores", "Autores", "autores"),
    ("listar_editoras", "editoras", "Editoras", "editoras"),
    ("listar_exemplares", "exemplares", "Exemplares", "exemplares"),
    ("listar_leitores", "leitores", "Leitores", "leitores"),
    ("listar_emprestimos", "emprestimos", "Empréstimos", "emprestimos"),
]
# todas as tabelas do banco, para o resumo da pagina inicial (livros_autores nao tem pagina propria)
RESUMO = [(t, ep) for ep, _, _, t in TABELAS[:3]] + [("livros_autores", None)] + \
         [(t, ep) for ep, _, _, t in TABELAS[3:]]

app = Flask(__name__)


# ---------------------------------------------------------------------------
# Banco de dados: uma conexao por requisicao
# ---------------------------------------------------------------------------
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row  # acesso as colunas pelo nome
    return g.db


@app.teardown_appcontext
def fechar_db(_erro=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def consultar(sql, params=(), um=False):
    cursor = get_db().execute(sql, params)
    return cursor.fetchone() if um else cursor.fetchall()


def contar(tabela):
    # 'tabela' vem sempre das constantes do programa, nunca do usuario
    return consultar(f"SELECT COUNT(*) AS n FROM {tabela}", um=True)["n"]


def nao_encontrado(mensagem):
    abort(404, description=mensagem)


def data_valida(texto):
    """Devolve 'AAAA-MM-DD' se o texto for uma data valida; senao, string vazia."""
    try:
        return date.fromisoformat(texto).isoformat()
    except ValueError:
        return ""


def hoje():
    """Data de referencia dos atrasos (veja BIBLIOTECA_HOJE no topo do arquivo)."""
    fixa = data_valida(os.environ.get("BIBLIOTECA_HOJE", "").strip())
    return date.fromisoformat(fixa) if fixa else date.today()


def emprestimos_com_andamento(onde="1 = 1", params=None, ordem="data_emprestimo_iso DESC, id_emprestimo DESC"):
    """
    Linhas de v_emprestimo com duas colunas calculadas, que dependem da data de hoje:
      andamento    'devolvido', 'atrasado' (em aberto e com prazo vencido) ou 'no_prazo'
      dias_atraso  dias de atraso dos emprestimos em aberto vencidos (0 nos demais)
    'onde' e 'ordem' sao trechos de SQL escritos aqui no programa; o que vem do usuario
    entra sempre por 'params' (parametros nomeados).
    """
    parametros = {"hoje": hoje().isoformat(), **(params or {})}
    return consultar(
        f"""
        SELECT * FROM (
            SELECT v.*,
                   CASE WHEN v.data_devolucao IS NOT NULL THEN 'devolvido'
                        WHEN v.data_prevista_iso < :hoje   THEN 'atrasado'
                        ELSE 'no_prazo' END AS andamento,
                   CASE WHEN v.data_devolucao IS NULL AND v.data_prevista_iso < :hoje
                        THEN CAST(julianday(:hoje) - julianday(v.data_prevista_iso) AS INTEGER)
                        ELSE 0 END AS dias_atraso
            FROM v_emprestimo v
        )
        WHERE {onde}
        ORDER BY {ordem}
        """,
        parametros,
    )


# ---------------------------------------------------------------------------
# Filtros Jinja2
# ---------------------------------------------------------------------------
def para_data(valor):
    """Aceita um date ou um texto 'DD/MM/AAAA' e devolve um date."""
    if isinstance(valor, str):
        return datetime.strptime(valor[:10], "%d/%m/%Y").date()
    return valor


@app.template_filter("data_br")
def data_br(valor):
    """date (ou texto 'DD/MM/AAAA') -> 05/12/2026; sem data -> traco"""
    if valor is None or valor == "":
        return "—"
    return para_data(valor).strftime("%d/%m/%Y")


@app.template_filter("rotulo")
def rotulo(valor):
    return ROTULOS.get(valor, valor)


@app.template_filter("dias")
def dias(quantidade):
    return f"{quantidade} {'dia' if quantidade == 1 else 'dias'}"


# ---------------------------------------------------------------------------
# Menu lateral (disponivel em todos os templates) e pagina de erro
# ---------------------------------------------------------------------------
@app.context_processor
def injetar_menu():
    return {
        "tabelas": [
            {"endpoint": ep, "secao": secao, "rotulo": rot, "tabela": tabela,
             "total": contar(tabela)}
            for ep, secao, rot, tabela in TABELAS
        ]
    }


@app.errorhandler(404)
def pagina_404(erro):
    mensagem = "Página não encontrada."
    if erro.description != NotFound.description:
        mensagem = erro.description
    return render_template("erro.html", mensagem=mensagem), 404


# ---------------------------------------------------------------------------
# Prazos de devolucao: cada emprestimo em aberto vira uma barra sobre um eixo de datas
# ---------------------------------------------------------------------------
def montar_prazos(linhas, hoje_):
    """
    Posiciona (em %) cada emprestimo em aberto sobre um eixo comum de datas.
    Cada barra tem ate tres trechos:
      decorrido  do emprestimo ate hoje (ou ate o prazo, se ele ja venceu)
      restante   de hoje ate o prazo, quando ainda esta no prazo
      atraso     do prazo ate hoje, quando esta atrasado
    """
    if not linhas:
        return None, []

    emprestados = [date.fromisoformat(l["data_emprestimo_iso"]) for l in linhas]
    previstos = [date.fromisoformat(l["data_prevista_iso"]) for l in linhas]
    ini = min(emprestados)
    fim = max(max(previstos), hoje_)
    total = max((fim - ini).days, 1)

    def pos(dia):
        return round((dia - ini).days / total * 100, 2)

    marcas = []  # uma marca por semana, sempre na segunda-feira
    dia = ini + timedelta(days=(7 - ini.weekday()) % 7)
    while dia <= fim:
        marcas.append({"pos": pos(dia), "rotulo": dia.strftime("%d/%m")})
        dia += timedelta(days=7)
    eixo = {"marcas": marcas, "hoje": pos(hoje_)}

    barras = []
    for linha in linhas:
        d = dict(linha)
        emp = date.fromisoformat(d["data_emprestimo_iso"])
        prev = date.fromisoformat(d["data_prevista_iso"])
        limite = min(hoje_, prev)
        d["decorrido"] = {"esq": pos(emp), "larg": max(round(pos(limite) - pos(emp), 2), 0.8)}
        d["restante"] = ({"esq": pos(hoje_), "larg": round(pos(prev) - pos(hoje_), 2)}
                         if prev > hoje_ else None)
        d["trecho_atraso"] = ({"esq": pos(prev), "larg": round(pos(hoje_) - pos(prev), 2)}
                              if prev < hoje_ else None)
        barras.append(d)
    return eixo, barras


@app.route("/")
def index():
    hoje_ = hoje()
    abertos = emprestimos_com_andamento("aberto = 1", ordem="data_prevista_iso, id_emprestimo")
    eixo, prazos = montar_prazos(abertos, hoje_)
    resumo = [
        {"tabela": tabela, "endpoint": endpoint, "total": contar(tabela),
         "colunas": [c["name"] for c in consultar(f"PRAGMA table_info({tabela})")]}
        for tabela, endpoint in RESUMO
    ]
    return render_template("index.html", hoje=hoje_, eixo=eixo, prazos=prazos,
                           contagem=Counter(l["andamento"] for l in abertos), resumo=resumo)


# ---------------------------------------------------------------------------
# Livros (catalogo)
# ---------------------------------------------------------------------------
@app.route("/livros")
def listar_livros():
    filtro = {
        "editora": request.args.get("editora", default=0, type=int),
        "q": request.args.get("q", "").strip(),
        "disponiveis": 1 if request.args.get("disponiveis") == "1" else 0,
    }
    livros = consultar(
        """
        SELECT * FROM v_livro
        WHERE (:editora = 0 OR id_editora = :editora)
          AND (:q = '' OR titulo LIKE '%' || :q || '%' OR autores LIKE '%' || :q || '%'
                       OR isbn LIKE '%' || :q || '%')
          AND (:disponiveis = 0 OR disponiveis > 0)
        ORDER BY titulo
        """,
        filtro,
    )
    editoras = consultar("SELECT id_editora, nome FROM editoras ORDER BY nome")
    return render_template("livros.html", livros=livros, editoras=editoras, filtro=filtro,
                           total=contar("livros"))


@app.route("/livro/<int:id_livro>")
def detalhe_livro(id_livro):
    livro = consultar("SELECT * FROM v_livro WHERE id_livro = ?", (id_livro,), um=True)
    if livro is None:
        nao_encontrado(f"O livro {id_livro} não existe.")
    autores = consultar(
        """
        SELECT a.id_autor, a.nome, a.nacionalidade
        FROM livros_autores la JOIN autores a ON a.id_autor = la.id_autor
        WHERE la.id_livro = ? ORDER BY a.nome
        """,
        (id_livro,))
    exemplares = consultar(
        """
        SELECT x.id_exemplar, x.codigo_barras, x.situacao,
               (SELECT m.id_emprestimo FROM emprestimos m
                 WHERE m.id_exemplar = x.id_exemplar AND m.data_devolucao IS NULL) AS id_emprestimo_aberto
        FROM exemplares x WHERE x.id_livro = ? ORDER BY x.id_exemplar
        """,
        (id_livro,))
    historico = emprestimos_com_andamento("id_livro = :id_livro", {"id_livro": id_livro})
    return render_template("livro_detalhe.html", livro=livro, autores=autores,
                           exemplares=exemplares, historico=historico)


# ---------------------------------------------------------------------------
# Autores
# ---------------------------------------------------------------------------
@app.route("/autores")
def listar_autores():
    filtro = {"q": request.args.get("q", "").strip()}
    autores = consultar(
        """
        SELECT a.id_autor, a.nome, a.nacionalidade,
               (SELECT COUNT(*) FROM livros_autores la WHERE la.id_autor = a.id_autor) AS livros
        FROM autores a
        WHERE (:q = '' OR a.nome LIKE '%' || :q || '%' OR a.nacionalidade LIKE '%' || :q || '%')
        ORDER BY a.nome
        """,
        filtro,
    )
    return render_template("autores.html", autores=autores, filtro=filtro, total=contar("autores"))


@app.route("/autor/<int:id_autor>")
def detalhe_autor(id_autor):
    autor = consultar("SELECT * FROM autores WHERE id_autor = ?", (id_autor,), um=True)
    if autor is None:
        nao_encontrado(f"O autor {id_autor} não existe.")
    livros = consultar(
        """
        SELECT v.* FROM v_livro v JOIN livros_autores la ON la.id_livro = v.id_livro
        WHERE la.id_autor = ? ORDER BY v.titulo
        """,
        (id_autor,))
    return render_template("autor_detalhe.html", autor=autor, livros=livros)


# ---------------------------------------------------------------------------
# Editoras
# ---------------------------------------------------------------------------
@app.route("/editoras")
def listar_editoras():
    editoras = consultar(
        """
        SELECT e.id_editora, e.nome,
               (SELECT COUNT(*) FROM livros l WHERE l.id_editora = e.id_editora) AS livros
        FROM editoras e ORDER BY e.nome
        """
    )
    return render_template("editoras.html", editoras=editoras)


# ---------------------------------------------------------------------------
# Exemplares
# ---------------------------------------------------------------------------
@app.route("/exemplares")
def listar_exemplares():
    filtro = {
        "situacao": request.args.get("situacao", "").strip(),
        "q": request.args.get("q", "").strip(),
    }
    if filtro["situacao"] not in SITUACOES:
        filtro["situacao"] = ""
    exemplares = consultar(
        """
        SELECT x.id_exemplar, x.id_livro, l.titulo, x.codigo_barras, x.situacao,
               (SELECT m.id_emprestimo FROM emprestimos m
                 WHERE m.id_exemplar = x.id_exemplar AND m.data_devolucao IS NULL) AS id_emprestimo_aberto
        FROM exemplares x JOIN livros l ON l.id_livro = x.id_livro
        WHERE (:situacao = '' OR x.situacao = :situacao)
          AND (:q = '' OR l.titulo LIKE '%' || :q || '%' OR x.codigo_barras LIKE '%' || :q || '%')
        ORDER BY l.titulo, x.id_exemplar
        """,
        filtro,
    )
    return render_template("exemplares.html", exemplares=exemplares, situacoes=SITUACOES,
                           filtro=filtro, total=contar("exemplares"))


# ---------------------------------------------------------------------------
# Leitores
# ---------------------------------------------------------------------------
@app.route("/leitores")
def listar_leitores():
    parametros = {"q": request.args.get("q", "").strip(), "hoje": hoje().isoformat()}
    leitores = consultar(
        """
        SELECT r.id_leitor, r.nome, r.email, r.data_cadastro,
               (SELECT COUNT(*) FROM emprestimos m WHERE m.id_leitor = r.id_leitor) AS emprestimos,
               (SELECT COUNT(*) FROM v_emprestimo v
                 WHERE v.id_leitor = r.id_leitor AND v.aberto = 1) AS em_aberto,
               (SELECT COUNT(*) FROM v_emprestimo v
                 WHERE v.id_leitor = r.id_leitor AND v.aberto = 1
                   AND v.data_prevista_iso < :hoje) AS atrasados
        FROM leitores r
        WHERE (:q = '' OR r.nome LIKE '%' || :q || '%' OR r.email LIKE '%' || :q || '%')
        ORDER BY r.nome
        """,
        parametros,
    )
    return render_template("leitores.html", leitores=leitores, filtro={"q": parametros["q"]},
                           total=contar("leitores"))


@app.route("/leitor/<int:id_leitor>")
def detalhe_leitor(id_leitor):
    leitor = consultar("SELECT * FROM leitores WHERE id_leitor = ?", (id_leitor,), um=True)
    if leitor is None:
        nao_encontrado(f"O leitor {id_leitor} não existe.")
    historico = emprestimos_com_andamento("id_leitor = :id_leitor", {"id_leitor": id_leitor})
    contagem = Counter(l["andamento"] for l in historico)
    return render_template("leitor_detalhe.html", leitor=leitor, historico=historico, contagem=contagem)


# ---------------------------------------------------------------------------
# Emprestimos
# ---------------------------------------------------------------------------
@app.route("/emprestimos")
def listar_emprestimos():
    filtro = {
        "andamento": request.args.get("andamento", "").strip(),
        "leitor": request.args.get("leitor", default=0, type=int),
        "q": request.args.get("q", "").strip(),
    }
    if filtro["andamento"] not in ANDAMENTOS:
        filtro["andamento"] = ""
    emprestimos = emprestimos_com_andamento(
        """(:andamento = '' OR andamento = :andamento)
           AND (:leitor = 0 OR id_leitor = :leitor)
           AND (:q = '' OR titulo LIKE '%' || :q || '%')""",
        filtro,
    )
    leitores = consultar("SELECT id_leitor, nome FROM leitores ORDER BY nome")
    return render_template("emprestimos.html", emprestimos=emprestimos, leitores=leitores,
                           andamentos=ANDAMENTOS, filtro=filtro, total=contar("emprestimos"))


@app.route("/emprestimo/<int:id_emprestimo>")
def detalhe_emprestimo(id_emprestimo):
    linhas = emprestimos_com_andamento("id_emprestimo = :id", {"id": id_emprestimo})
    if not linhas:
        nao_encontrado(f"O empréstimo {id_emprestimo} não existe.")
    emprestimo = linhas[0]
    leitor = consultar("SELECT * FROM leitores WHERE id_leitor = ?", (emprestimo["id_leitor"],), um=True)
    livro = consultar("SELECT * FROM v_livro WHERE id_livro = ?", (emprestimo["id_livro"],), um=True)
    return render_template("emprestimo_detalhe.html", e=emprestimo, leitor=leitor, livro=livro)


# ---------------------------------------------------------------------------
# Execucao local (em hospedagem, o servidor WSGI importa 'app' diretamente)
# ---------------------------------------------------------------------------
def porta_livre(host, porta):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.2)
        return sock.connect_ex((host, porta)) != 0


def escolher_porta(host="127.0.0.1", porta_inicial=5000):
    porta = porta_inicial
    while not porta_livre(host, porta):
        porta += 1
    return porta


if __name__ == "__main__":
    if not os.path.exists(DB_PATH):
        raise SystemExit("Banco biblioteca.db não encontrado. Rode antes: python gerar_csv.py e python criar_banco.py")
    porta = escolher_porta()
    print(f"Servidor em http://127.0.0.1:{porta}")
    app.run(debug=True, port=porta, use_reloader=False)
