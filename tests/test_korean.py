"""한국어 조사 선택 — 한글 받침과 영문 기술명의 독음 끝소리."""

import pytest

from app.services.korean import josa, resolve_particles


@pytest.mark.parametrize(
    ("word", "eul", "ro"),
    [
        ("운영", "운영을", "운영으로"),
        ("개발", "개발을", "개발로"),          # ㄹ 받침 + 로
        ("시스템", "시스템을", "시스템으로"),
        ("배치", "배치를", "배치로"),
        ("Python", "Python을", "Python으로"),  # 파이썬
        ("Kafka", "Kafka를", "Kafka로"),
        ("MySQL", "MySQL을", "MySQL로"),       # …큐엘
        ("AWS", "AWS를", "AWS로"),
        ("Git", "Git을", "Git으로"),           # 깃
        ("Spring", "Spring을", "Spring으로"),
        ("Spring Boot", "Spring Boot를", "Spring Boot로"),
        ("React", "React를", "React로"),
        ("Hadoop", "Hadoop을", "Hadoop으로"),
        ("BeautifulSoup", "BeautifulSoup를", "BeautifulSoup로"),
        ("Oracle", "Oracle을", "Oracle로"),
        ("Slack", "Slack을", "Slack으로"),
        ("GitLab", "GitLab을", "GitLab으로"),
        ("GitHub", "GitHub를", "GitHub로"),
        ("Datadog", "Datadog을", "Datadog으로"),
        ("C++", "C++를", "C++로"),
        ("C#", "C#을", "C#으로"),
        (".NET", ".NET을", ".NET으로"),
        ("Node.js", "Node.js를", "Node.js로"),
        ("R", "R을", "R로"),
        ("C", "C를", "C로"),
        ("S3", "S3를", "S3로"),
        ("Java11", "Java11을", "Java11으로"),
    ],
)
def test_josa(word, eul, ro):
    assert josa(word, "을(를)") == eul
    assert josa(word, "으로(로)") == ro


def test_other_particle_pairs():
    assert josa("Kubernetes", "과(와)") == "Kubernetes와"
    assert josa("MySQL", "과(와)") == "MySQL과"
    assert josa("Python", "이(가)") == "Python이"
    assert josa("Go", "은(는)") == "Go는"
    assert josa("Redis", "이나(나)") == "Redis나"


def test_resolve_looks_inside_quotes_and_keeps_unknowns():
    text = '주요 업무에 "정산 배치 운영"이(가) 있고 「결제」과(와) Python으로(로) 하며 ★이(가) 남는다'
    assert resolve_particles(text) == '주요 업무에 "정산 배치 운영"이 있고 「결제」와 Python으로 하며 ★이(가) 남는다'


def test_unknown_word_keeps_marker():
    assert josa("", "을(를)") == "을(를)"
    assert josa("→", "을(를)") == "→을(를)"
