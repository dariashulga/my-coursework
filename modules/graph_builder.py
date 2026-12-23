import networkx as nx
from pyvis.network import Network
import os
import re
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
from datetime import datetime

# Корень проекта: пути к артефактам не зависят от текущей рабочей директории
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DATA_DIR = os.path.join(_PROJECT_ROOT, "data")


def _naive(dt):
    """Приводит дату к naive-виду, чтобы сравнение не падало на смеси aware/naive."""
    if dt is None:
        return None
    return dt.replace(tzinfo=None) if getattr(dt, "tzinfo", None) is not None else dt


def get_cosine_similarity(text1, text2):
    """Считает косинусное сходство двух текстов по TF-IDF (от 0.0 до 1.0)."""
    if not text1 or not text2 or len(text1) < 50 or len(text2) < 50:
        return 0.0
    try:
        vectorizer = TfidfVectorizer(ngram_range=(1, 2), min_df=1)
        tfidf = vectorizer.fit_transform([text1, text2])
        return float(cosine_similarity(tfidf[0:1], tfidf[1:2])[0][0])
    except Exception:
        return 0.0


def build_propagation_graph(articles, winner=None, similarity_threshold=0.22):
    """
    Строит профессиональный кластерный граф OSINT:
    1. Группирует статьи по реальным сюжетам (кластерам) через TF-IDF.
    2. Выделяет первоисточник ДЛЯ КАЖДОГО СЮЖЕТА отдельно.
    3. Исключает ложные связи между разрозненными новостями.
    """
    G = nx.DiGraph()

    if not articles:
        return ""

    n = len(articles)

    # --- 1. КЛАСТЕРИЗАЦИЯ СТАТЕЙ ПО СЮЖЕТАМ ---
    # Создаем матрицу смежности для связей по смысловому сходству
    adj_matrix = [[False] * n for _ in range(n)]

    for i in range(n):
        for j in range(i + 1, n):
            art1 = articles[i]
            art2 = articles[j]

            # 1. Прямое сходство текстов
            sim = get_cosine_similarity(art1.get('text', ''), art2.get('text', ''))

            # 2. Пересечение ключевых слов в заголовке
            words1 = set(re.findall(r'[а-яа-ёa-z0-9]{4,}', art1['title'].lower()))
            words2 = set(re.findall(r'[а-яа-ёa-z0-9]{4,}', art2['title'].lower()))
            common_words = words1.intersection(words2)

            # Бонус, если ключевые слова заголовка совпадают (например, "пенсионерка", "54", "тысяч")
            if len(common_words) >= 2:
                sim += 0.25

            if sim >= similarity_threshold:
                adj_matrix[i][j] = True
                adj_matrix[j][i] = True

    # --- 2. ВЫДЕЛЕНИЕ КОМПОНЕНТ СВЯЗНОСТИ (СЮЖЕТОВ) ---
    visited = [False] * n
    clusters = []

    for i in range(n):
        if not visited[i]:
            cluster = []
            queue = [i]
            visited[i] = True

            while queue:
                curr = queue.pop(0)
                cluster.append(articles[curr])
                for neighbor in range(n):
                    if adj_matrix[curr][neighbor] and not visited[neighbor]:
                        visited[neighbor] = True
                        queue.append(neighbor)

            clusters.append(cluster)

    # --- 3. ПОСТРОЕНИЕ ГРАФА ПО КЛАСТЕРАМ ---
    for cluster_idx, cluster in enumerate(clusters):
        # Первоисточник сюжета: если глобальный победитель входит в этот кластер —
        # показываем именно его (иначе вкладки «Первоисточник» и «Граф» противоречат друг другу),
        # иначе применяем тот же каскад, что и в aggregator: дата → надёжность → уникальность.
        cluster_urls = {a['url'] for a in cluster}

        if winner and winner.get('url') in cluster_urls:
            cluster_winner = next(a for a in cluster if a['url'] == winner['url'])
        else:
            cluster_winner = min(
                cluster,
                key=lambda x: (
                    _naive(x.get('date')) is None,
                    _naive(x.get('date')) or datetime.max,
                    -(x.get('reliability_score') or 0),
                    -(x.get('unique_score') or 0),
                )
            )

        # Добавляем узлы кластера
        for art in cluster:
            url = art['url']
            domain = art['domain']
            is_cluster_winner = (url == cluster_winner['url'])
            date_str = art['date'].strftime('%d.%m.%Y %H:%M') if art.get('date') else 'неизвестна'

            if is_cluster_winner and len(cluster) > 1:
                node_color = {
                    "background": "#7C5CFF",
                    "border": "#C4B5FD",
                    "highlight": {"background": "#8B6DFF", "border": "#DDD6FE"},
                }
                label = f"ПЕРВОИСТОЧНИК\n{domain}"
                shape = "box"
                size = 30
            elif is_cluster_winner and len(cluster) == 1:
                node_color = {
                    "background": "#241B3A",
                    "border": "#7C5CFF",
                    "highlight": {"background": "#2E2347", "border": "#A78BFA"},
                }
                label = f"{domain}\nодиночная новость"
                shape = "box"
                size = 20
            else:
                node_color = {
                    "background": "#14141C",
                    "border": "#4C3A8F",
                    "highlight": {"background": "#1C1C27", "border": "#7C5CFF"},
                }
                label = domain
                shape = "dot"
                size = 20

            G.add_node(
                url,
                label=label,
                title=f"Сюжет №{cluster_idx + 1}\nДомен: {domain}\nЗаголовок: {art['title']}\nДата: {date_str}",
                color=node_color,
                shape=shape,
                size=size,
                borderWidth=2,
                borderWidthSelected=3,
                shapeProperties={"borderRadius": 10},
                font={"face": "Inter, Segoe UI, sans-serif", "size": 13, "color": "#EDEDF2"},
                margin=10
            )

        # Соединяем рерайтеры со своим локальным первоисточником
        if len(cluster) > 1:
            for art in cluster:
                if art['url'] == cluster_winner['url']:
                    continue

                # Расчет прямого сходства с первоисточником сюжета
                direct_sim = get_cosine_similarity(cluster_winner.get('text', ''), art.get('text', ''))
                # Честный нормированный процент: косинус TF-IDF по униграммам и биграммам (0–100 %)
                sim_percent = int(round(direct_sim * 100))

                # Расчет задержки во времени (возможна и отрицательная: материал вышел раньше
                # первоисточника, если победитель выбран каскадом по надёжности)
                time_delay = "одновременно"
                if cluster_winner.get('date') and art.get('date'):
                    diff_sec = (art['date'] - cluster_winner['date']).total_seconds()
                    if abs(diff_sec) >= 60:
                        hours = int(abs(diff_sec) // 3600)
                        minutes = int((abs(diff_sec) % 3600) // 60)
                        delta = f"{hours}ч {minutes:02d}м" if hours > 0 else f"{minutes}м"
                        time_delay = f"+{delta}" if diff_sec > 0 else f"−{delta}"

                G.add_edge(
                    cluster_winner['url'],
                    art['url'],
                    title=f"Задержка: {time_delay} | Сходство: {sim_percent}%",
                    label=f"{time_delay} · {sim_percent}%",
                    color={"color": "rgba(124,92,255,0.38)", "highlight": "#A78BFA", "hover": "#A78BFA"},
                    font={"face": "Inter, Segoe UI, sans-serif", "size": 10, "color": "#8E8EA3",
                          "strokeWidth": 0, "align": "top"},
                    smooth={"enabled": True, "type": "continuous", "roundness": 0.25},
                    width=1.2
                )

    # --- 4. СОХРАНЕНИЕ HTML С НАСТРОЙКОЙ ФИЗИКИ ---
    # Тёмная тема графа: чёрный холст, фиолетовые связи, без «плоских» узлов
    net = Network(height="620px", width="100%", directed=True, notebook=False,
                  bgcolor="#08080B", font_color="#EDEDF2", cdn_resources="in_line")
    net.from_nx(G)

    net.set_options("""
    var options = {
      "background": "#08080B",
      "interaction": {"hover": true, "tooltipDelay": 120, "navigationButtons": false, "keyboard": false},
      "nodes": {
        "shadow": {"enabled": true, "color": "rgba(124,92,255,0.35)", "size": 22, "x": 0, "y": 6},
        "font": {"face": "Inter, Segoe UI, sans-serif", "size": 13, "color": "#EDEDF2"}
      },
      "edges": {
        "arrows": {"to": {"enabled": true, "scaleFactor": 0.6}},
        "shadow": {"enabled": false},
        "width": 1.2
      },
      "physics": {
        "solver": "forceAtlas2Based",
        "forceAtlas2Based": {
          "gravitationalConstant": -45,
          "centralGravity": 0.02,
          "springLength": 190,
          "springConstant": 0.05,
          "damping": 0.6,
          "avoidOverlap": 0.6
        },
        "stabilization": {"enabled": true, "iterations": 250, "updateInterval": 25, "fit": true},
        "minVelocity": 0.5
      }
    }
    """)

    os.makedirs(_DATA_DIR, exist_ok=True)
    html_path = os.path.join(_DATA_DIR, "propagation_graph.html")

    # ВАЖНО: пишем HTML сами в UTF-8. Стандартный net.save_graph() открывает файл
    # в системной кодировке (на Windows это cp1251) и падает на кириллице и
    # встроенных JS-ресурсах vis-network.
    html_document = net.generate_html()

    # Streamlit рендерит вкладки целиком, но неактивные скрыты — при инициализации
    # vis-network получает нулевую ширину и рисует узлы за пределами видимой области.
    # Поэтому принудительно подгоняем масштаб при показе вкладки и при изменении размера.
    fit_script = """
<style>
  html, body { margin:0 !important; padding:0 !important; background:#08080B !important;
               overflow:hidden !important; }
  #mynetwork { border:none !important; }
</style>
<script>
(function () {
  function fitGraph() {
    try {
      if (!window.network || !network.fit) { return; }
      network.fit({ animation: false });
    } catch (e) {}
  }
  setTimeout(fitGraph, 700);
  setTimeout(fitGraph, 1600);
  setTimeout(fitGraph, 3000);
  window.addEventListener("load", function () { setTimeout(fitGraph, 300); });
  if (window.network && window.network.once) {
    try {
      network.once("stabilizationIterationsDone", function () { setTimeout(fitGraph, 50); });
    } catch (e) {}
  }
  if (window.ResizeObserver && document.body) {
    new ResizeObserver(function () { setTimeout(fitGraph, 200); }).observe(document.body);
  }
})();
</script>
</body>"""
    html_document = html_document.replace("</body>", fit_script)

    with open(html_path, "w", encoding="utf-8") as html_file:
        html_file.write(html_document)

    return html_path