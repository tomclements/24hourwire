from collections import OrderedDict

CODE = 'ko'
NAME = '한국어'

FEEDS = [
    ('연합뉴스', 'https://news.google.com/rss/search?q=site:yna.co.kr&hl=ko&gl=KR&ceid=KR:ko'),
    ('KBS', 'https://news.google.com/rss/search?q=site:kbs.co.kr&hl=ko&gl=KR&ceid=KR:ko'),
    ('MBC', 'https://news.google.com/rss/search?q=site:imbc.com&hl=ko&gl=KR&ceid=KR:ko'),
    ('SBS', 'https://news.google.com/rss/search?q=site:sbs.co.kr&hl=ko&gl=KR&ceid=KR:ko'),
    ('조선일보', 'https://news.google.com/rss/search?q=site:chosun.com&hl=ko&gl=KR&ceid=KR:ko'),
    ('중앙일보', 'https://news.google.com/rss/search?q=site:joongang.co.kr&hl=ko&gl=KR&ceid=KR:ko'),
    ('동아일보', 'https://news.google.com/rss/search?q=site:donga.com&hl=ko&gl=KR&ceid=KR:ko'),
    ('한겨레', 'https://news.google.com/rss/search?q=site:hani.co.kr&hl=ko&gl=KR&ceid=KR:ko'),
    ('경향신문', 'https://news.google.com/rss/search?q=site:khan.co.kr&hl=ko&gl=KR&ceid=KR:ko'),
    ('BBC 한국어', 'https://news.google.com/rss/search?q=site:bbc.com/korean&hl=ko&gl=KR&ceid=KR:ko'),
    
    # Category-specific feeds
    # Sports
    ('네이버 스포츠', 'https://sports.news.naver.com/sports/index.nhn'),
    ('스포츠동아', 'https://sports.donga.com/rss'),
    ('일간스포츠', 'https://isplus.joins.com/rss/'),
    ('스포츠서울', 'https://www.sportsseoul.com/rss/'),
    ('스포츠조선', 'https://sports.chosun.com/rss/'),
    ('연합뉴스 스포츠', 'https://www.yna.co.kr/rss/sports.xml'),
    ('KBS 스포츠', 'https://news.kbs.co.kr/sports/rss'),
    ('SBS 스포츠', 'https://www.sbs.co.kr/news/sports/rss'),
    ('MBC 스포츠', 'https://imnews.imbc.com/sports/rss'),
    
    # Business
    ('네이버 경제', 'https://news.naver.com/main/list.nhn?mode=LS2D&mid=shm&sid1=101&sid2=259'),
    ('조선일보 경제', 'https://news.chosun.com/site/data/rss/economy.xml'),
    ('중앙일보 경제', 'https://news.joins.com/rss/economy'),
    ('동아일보 경제', 'https://news.donga.com/rss/Economy.xml'),
    ('한겨레 경제', 'https://www.hani.co.kr/rss/economy/'),
    ('연합뉴스 경제', 'https://www.yna.co.kr/rss/economy.xml'),
    
    # Technology
    ('네이버 IT', 'https://news.naver.com/main/list.nhn?mode=LS2D&mid=shm&sid1=105&sid2=226'),
    ('동아일보 IT', 'https://news.donga.com/rss/IT.xml'),
    ('조선일보 IT', 'https://news.chosun.com/site/data/rss/it.xml'),
    ('중앙일보 IT', 'https://news.joins.com/rss/scienceit'),
    ('전자신문', 'https://www.etnews.com/rss'),
    ('디지털타임스', 'https://www.digitaltimes.co.kr/rss'),
    
    # World News
    ('BBC 한국어 국제', 'https://feeds.bbci.co.uk/korean/rss.xml'),
    ('연합뉴스 국제', 'https://www.yna.co.kr/rss/international.xml'),
    ('KBS 국제', 'https://news.kbs.co.kr/world/rss'),
    ('SBS 국제', 'https://www.sbs.co.kr/news/international/rss'),
    ('조선일보 국제', 'https://news.chosun.com/site/data/rss/international.xml'),
    ('중앙일보 국제', 'https://news.joins.com/rss/world'),
    
    # Science
    ('네이버 과학', 'https://news.naver.com/main/list.nhn?mode=LS2D&mid=shm&sid1=105&sid2=228'),
    ('동아일보 과학', 'https://news.donga.com/rss/Science.xml'),
    ('조선일보 과학', 'https://news.chosun.com/site/data/rss/science.xml'),
    ('중앙일보 과학', 'https://news.joins.com/rss/scienceit'),
    
    # Health
    ('네이버 건강', 'https://news.naver.com/main/list.nhn?mode=LS2D&mid=shm&sid1=103&sid2=241'),
    ('동아일보 건강', 'https://news.donga.com/rss/Health.xml'),
    ('조선일보 건강', 'https://news.chosun.com/site/data/rss/health.xml'),
    ('중앙일보 건강', 'https://news.joins.com/rss/health'),
    
    # Entertainment
    ('네이버 연예', 'https://news.naver.com/main/list.nhn?mode=LS2D&mid=shm&sid1=103&sid2=241'),
    ('조선일보 연예', 'https://news.chosun.com/site/data/rss/ent.xml'),
    ('중앙일보 연예', 'https://news.joins.com/rss/entertainment'),
    ('스포츠동아 연예', 'https://sports.donga.com/entertain/rss'),
    
    # Politics
    ('네이버 정치', 'https://news.naver.com/main/list.nhn?mode=LS2D&mid=shm&sid1=100&sid2=264'),
    ('조선일보 정치', 'https://news.chosun.com/site/data/rss/politics.xml'),
    ('중앙일보 정치', 'https://news.joins.com/rss/politics'),
    ('동아일보 정치', 'https://news.donga.com/rss/Politics.xml'),
    ('한겨레 정치', 'https://www.hani.co.kr/rss/politics/'),
    ('경향신문 정치', 'https://www.khan.co.kr/rss/rssdata/politics_news.xml'),
    ('연합뉴스 정치', 'https://www.yna.co.kr/rss/politics.xml'),
]

SOURCE_INFO = {
    '연합뉴스': ('Center', '#666', 'https://mediabiasfactcheck.com/yonhap-news-agency/'),
    'KBS': ('Center', '#666', 'https://mediabiasfactcheck.com/kbs/'),
    'MBC': ('Center', '#666', 'https://mediabiasfactcheck.com/mbc/'),
    'SBS': ('Center', '#666', 'https://mediabiasfactcheck.com/sbs/'),
    '조선일보': ('Right-Center', '#777', 'https://mediabiasfactcheck.com/chosun-ilbo/'),
    '중앙일보': ('Center', '#666', 'https://mediabiasfactcheck.com/joongang-ilbo/'),
    '동아일보': ('Right-Center', '#777', 'https://mediabiasfactcheck.com/donga-ilbo/'),
    '한겨레': ('Left', '#999', 'https://mediabiasfactcheck.com/hankyoreh/'),
    '경향신문': ('Left-Center', '#888', 'https://mediabiasfactcheck.com/kyunghyang-shinmun/'),
    'BBC 한국어': ('Left-Center', '#888', 'https://mediabiasfactcheck.com/bbc/'),
    
    # Category-specific sources
    '네이버 스포츠': ('Center', '#666', 'https://mediabiasfactcheck.com/'),
    '스포츠동아': ('Center', '#666', 'https://mediabiasfactcheck.com/'),
    '일간스포츠': ('Center', '#666', 'https://mediabiasfactcheck.com/'),
    '스포츠서울': ('Center', '#666', 'https://mediabiasfactcheck.com/'),
    '스포츠조선': ('Right-Center', '#777', 'https://mediabiasfactcheck.com/chosun-ilbo/'),
    '연합뉴스 스포츠': ('Center', '#666', 'https://mediabiasfactcheck.com/yonhap-news-agency/'),
    'KBS 스포츠': ('Center', '#666', 'https://mediabiasfactcheck.com/kbs/'),
    'SBS 스포츠': ('Center', '#666', 'https://mediabiasfactcheck.com/sbs/'),
    'MBC 스포츠': ('Center', '#666', 'https://mediabiasfactcheck.com/mbc/'),
    '네이버 경제': ('Center', '#666', 'https://mediabiasfactcheck.com/'),
    '조선일보 경제': ('Right-Center', '#777', 'https://mediabiasfactcheck.com/chosun-ilbo/'),
    '중앙일보 경제': ('Center', '#666', 'https://mediabiasfactcheck.com/joongang-ilbo/'),
    '동아일보 경제': ('Right-Center', '#777', 'https://mediabiasfactcheck.com/donga-ilbo/'),
    '한겨레 경제': ('Left', '#999', 'https://mediabiasfactcheck.com/hankyoreh/'),
    '연합뉴스 경제': ('Center', '#666', 'https://mediabiasfactcheck.com/yonhap-news-agency/'),
    '네이버 IT': ('Center', '#666', 'https://mediabiasfactcheck.com/'),
    '동아일보 IT': ('Right-Center', '#777', 'https://mediabiasfactcheck.com/donga-ilbo/'),
    '조선일보 IT': ('Right-Center', '#777', 'https://mediabiasfactcheck.com/chosun-ilbo/'),
    '중앙일보 IT': ('Center', '#666', 'https://mediabiasfactcheck.com/joongang-ilbo/'),
    '전자신문': ('Center', '#666', 'https://mediabiasfactcheck.com/'),
    '디지털타임스': ('Center', '#666', 'https://mediabiasfactcheck.com/'),
    'BBC 한국어 국제': ('Left-Center', '#888', 'https://mediabiasfactcheck.com/bbc/'),
    '연합뉴스 국제': ('Center', '#666', 'https://mediabiasfactcheck.com/yonhap-news-agency/'),
    'KBS 국제': ('Center', '#666', 'https://mediabiasfactcheck.com/kbs/'),
    'SBS 국제': ('Center', '#666', 'https://mediabiasfactcheck.com/sbs/'),
    '조선일보 국제': ('Right-Center', '#777', 'https://mediabiasfactcheck.com/chosun-ilbo/'),
    '중앙일보 국제': ('Center', '#666', 'https://mediabiasfactcheck.com/joongang-ilbo/'),
    '네이버 과학': ('Center', '#666', 'https://mediabiasfactcheck.com/'),
    '동아일보 과학': ('Right-Center', '#777', 'https://mediabiasfactcheck.com/donga-ilbo/'),
    '조선일보 과학': ('Right-Center', '#777', 'https://mediabiasfactcheck.com/chosun-ilbo/'),
    '중앙일보 과학': ('Center', '#666', 'https://mediabiasfactcheck.com/joongang-ilbo/'),
    '네이버 건강': ('Center', '#666', 'https://mediabiasfactcheck.com/'),
    '동아일보 건강': ('Right-Center', '#777', 'https://mediabiasfactcheck.com/donga-ilbo/'),
    '조선일보 건강': ('Right-Center', '#777', 'https://mediabiasfactcheck.com/chosun-ilbo/'),
    '중앙일보 건강': ('Center', '#666', 'https://mediabiasfactcheck.com/joongang-ilbo/'),
    '네이버 연예': ('Center', '#666', 'https://mediabiasfactcheck.com/'),
    '조선일보 연예': ('Right-Center', '#777', 'https://mediabiasfactcheck.com/chosun-ilbo/'),
    '중앙일보 연예': ('Center', '#666', 'https://mediabiasfactcheck.com/joongang-ilbo/'),
    '스포츠동아 연예': ('Center', '#666', 'https://mediabiasfactcheck.com/'),
    '네이버 정치': ('Center', '#666', 'https://mediabiasfactcheck.com/'),
    '조선일보 정치': ('Right-Center', '#777', 'https://mediabiasfactcheck.com/chosun-ilbo/'),
    '중앙일보 정치': ('Center', '#666', 'https://mediabiasfactcheck.com/joongang-ilbo/'),
    '동아일보 정치': ('Right-Center', '#777', 'https://mediabiasfactcheck.com/donga-ilbo/'),
    '한겨레 정치': ('Left', '#999', 'https://mediabiasfactcheck.com/hankyoreh/'),
    '경향신문 정치': ('Left-Center', '#888', 'https://mediabiasfactcheck.com/kyunghyang-shinmun/'),
    '연합뉴스 정치': ('Center', '#666', 'https://mediabiasfactcheck.com/yonhap-news-agency/'),
}

DEFAULT_SOURCES = ['연합뉴스', 'KBS', '중앙일보', '한겨레', 'BBC 한국어', '경향신문']

SOURCES = [
    ('연합뉴스', 'Center'),
    ('KBS', 'Center'),
    ('MBC', 'Center'),
    ('SBS', 'Center'),
    ('중앙일보', 'Center'),
    ('한겨레', 'Left'),
    ('경향신문', 'Left-Center'),
    ('BBC 한국어', 'Left-Center'),
    ('조선일보', 'Right-Center'),
    ('동아일보', 'Right-Center'),
    
    # Category-specific sources
    ('네이버 스포츠', 'Center'),
    ('스포츠동아', 'Center'),
    ('일간스포츠', 'Center'),
    ('스포츠서울', 'Center'),
    ('스포츠조선', 'Right-Center'),
    ('연합뉴스 스포츠', 'Center'),
    ('KBS 스포츠', 'Center'),
    ('SBS 스포츠', 'Center'),
    ('MBC 스포츠', 'Center'),
    ('네이버 경제', 'Center'),
    ('조선일보 경제', 'Right-Center'),
    ('중앙일보 경제', 'Center'),
    ('동아일보 경제', 'Right-Center'),
    ('한겨레 경제', 'Left'),
    ('연합뉴스 경제', 'Center'),
    ('네이버 IT', 'Center'),
    ('동아일보 IT', 'Right-Center'),
    ('조선일보 IT', 'Right-Center'),
    ('중앙일보 IT', 'Center'),
    ('전자신문', 'Center'),
    ('디지털타임스', 'Center'),
    ('BBC 한국어 국제', 'Left-Center'),
    ('연합뉴스 국제', 'Center'),
    ('KBS 국제', 'Center'),
    ('SBS 국제', 'Center'),
    ('조선일보 국제', 'Right-Center'),
    ('중앙일보 국제', 'Center'),
    ('네이버 과학', 'Center'),
    ('동아일보 과학', 'Right-Center'),
    ('조선일보 과학', 'Right-Center'),
    ('중앙일보 과학', 'Center'),
    ('네이버 건강', 'Center'),
    ('동아일보 건강', 'Right-Center'),
    ('조선일보 건강', 'Right-Center'),
    ('중앙일보 건강', 'Center'),
    ('네이버 연예', 'Center'),
    ('조선일보 연예', 'Right-Center'),
    ('중앙일보 연예', 'Center'),
    ('스포츠동아 연예', 'Center'),
    ('네이버 정치', 'Center'),
    ('조선일보 정치', 'Right-Center'),
    ('중앙일보 정치', 'Center'),
    ('동아일보 정치', 'Right-Center'),
    ('한겨레 정치', 'Left'),
    ('경향신문 정치', 'Left-Center'),
    ('연합뉴스 정치', 'Center'),
]

CATEGORY_KEYWORDS = {
    'politics': [
        '정부', '대통령', '총리', '장관', '선거', '투표', '캠페인',
        '국회', '상원', '하원', '법률', '개혁', '정당',
        '국민의힘', '더불어민주당', '대통령실', '야당', '여당', '정치',
    ],
    'business': [
        '주식', '경제', '시장', '기업', '은행', '금융',
        '투자', '원화', '달러', '인플레이션', '실업', 'gdp', '성장',
        '주식', '배당', '신용', '부채', '수출', '수입',
        '산업', '무역', '고용', '급여', '세금', '코스피',
    ],
    'technology': [
        '기술', '인공지능', '소프트웨어', '사이버공격', '디지털',
        '로봇', '앱', '스마트폰', '인터넷', '컴퓨터', '데이터',
        '사이버보안', '알고리즘', '플랫폼', 'sns', '스타트업',
        '삼성', 'lg', 'sk', '네이버', '카카오', '구글', '애플', '현대',
    ],
    'science': [
        '과학', '연구', '발견', '종', '유전학', '기후',
        '지진', '화산', '행성', '우주', '물리학',
        '화학', '생물학', '연구소', '과학자', 'nasa',
        '화석', '진화', '생물다양성', '해양',
    ],
    'health': [
        '병원', '의사', '의학', '백신', '팬데믹', '건강', '질병',
        '치료', '바이러스', '의원', '환자', '수술', '요법', '증상',
        '진단', '제약', '영양', '운동', '코로나',
        '암', '당뇨', '심장', '뇌',
    ],
    'sports': [
        '축구', '리그', '챔피언스', '컵', '월드컵', '올림픽', '스포츠',
        '팀', '선수', '경기', '골', '테니스', '농구', '야구',
        '감독', '경기장', '대회', '심판',
        'k리그', '프로야구', '삼성', 'lg', '두산',
    ],
    'korea': [
        '한국', '대통령', '정부', '국회', '정치',
        '서울', '부산', '인천', '국민의힘', '더불어민주당', '대통령실', '야당', '여당',
        '아시아', '중국', '일본', '인도', '동남아시아', 'ASEAN', '아시아태평양',
    ],
    'world': [
        '우크라이나', '러시아', '중국', '이란', '이스라엘', '가자', '중동', '유럽',
        '아시아', '아프리카', '중남미', '전쟁', '외교', '이민',
        '난민', '세계', '국제', '유엔', '나토', '분쟁', '위기',
        '군사', '군', '평화', '합의', '조약', '제재', '북한', '한반도',
    ],
    'entertainment': [
        '영화', '배우', '여배우', '아카데미', '연예인',
        '음악', '앨범', '콘서트', '투어', '넷플릭스', '스트리밍', '흥행',
        '연극', '드라마', '시즌', '시즌 피날레',
        '가수', '밴드', '스포티파이', 'k팝', 'bts', '블랙핑크',
        '디즈니', '할리우드', '시상식', '레드카펫',
        '코미디', '공포',
        '게임', 'e스포츠', '유튜브', '틱톡',
        '인플루언서', '바이럴', '팟캐스트', '베스트셀러', '책',
        '텔레비전', '프로그램',
    ],
}

STOP_WORDS = {
    '의', '에', '는', '을', '를', '이', '가', '에서', '와', '과', '로', '으로',
    '도', '만', '부터', '까지', '한테', '에게', '보다', '처럼',
    '이다', '입니다', '했다', '합니다', '된다', '됩니다', '있는', '없는',
    '이것', '그것', '저것', '이런', '그런', '저런',
    '그', '저', '이', '그녀', '그들', '우리', '너희',
    '여기', '거기', '저기',
    '무엇', '누구', '언제', '어디', '왜', '어떻게',
    '새로운', '말했다', '밝혔다', '전했다',
}

SOURCE_ATTRIBUTION = r'\s*(연합뉴스|KBS|MBC|SBS|조선일보|중앙일보|동아일보|한겨레|경향신문|BBC)\s*$'

GENERIC_TEXT = [
    '종합 뉴스 보도',
    '에서 수집',
    '자세한 내용은 여기를 클릭',
]

CATEGORY_NAMES = OrderedDict([
    ('all', '전체'),
    ('most_covered', '가장 많이 본'),
    ('world', '세계'),
    ('korea', '한국'),
    ('politics', '정치'),
    ('business', '경제'),
    ('technology', '기술'),
    ('science', '과학'),
    ('health', '건강'),
    ('sports', '스포츠'),
    ('entertainment', '연예'),
])

CATEGORY_KEYWORDS_WEIGHTED = {
    'politics': {
        'high': ['대통령', '정부', '국회', '국민의힘', '더불어민주당', '대통령실'],
        'medium': ['총리', '장관', '선거', '투표', '캠페인', '상원', '하원', '법률', '개혁', '정당', '야당', '여당', '정치'],
        'low': []
    },
    'business': {
        'high': ['코스피', '원화', '달러', '주식', '배당', '인플레이션'],
        'medium': ['주식', '경제', '시장', '기업', '은행', '금융', '투자', '실업', 'gdp', '성장', '신용', '부채', '수출', '수입', '산업', '무역', '고용', '급여', '세금'],
        'low': []
    },
    'technology': {
        'high': ['인공지능', '사이버공격', '사이버보안', '알고리즘'],
        'medium': ['기술', '소프트웨어', '디지털', '로봇', '앱', '스마트폰', '인터넷', '컴퓨터', '데이터', '플랫폼', 'sns', '스타트업', '삼성', 'lg', 'sk', '네이버', '카카오', '구글', '애플', '현대'],
        'low': []
    },
    'science': {
        'high': ['nasa', '유전학', '진화', '생물다양성'],
        'medium': ['과학', '연구', '발견', '종', '기후', '지진', '화산', '행성', '우주', '물리학', '화학', '생물학', '연구소', '과학자', '화석', '해양'],
        'low': []
    },
    'health': {
        'high': ['병원', '의사', '의학', '백신', '팬데믹', '코로나', '암', '당뇨'],
        'medium': ['건강', '질병', '치료', '바이러스', '의원', '환자', '수술', '요법', '증상', '진단', '제약', '영양', '욕동', '심장', '뇌'],
        'low': []
    },
    'sports': {
        'high': ['k리그', '프로야구', '삼성', 'lg', '두산'],
        'medium': ['축구', '리그', '챔피언스', '컵', '월드컵', '올림픽', '스포츠', '팀', '선수', '경기', '골', '테니스', '농구', '야구', '감독', '경기장', '대회', '심판'],
        'low': []
    },
    'korea': {
        'high': ['한국', '대통령', '정부', '국회', '서울', '부산', '인천'],
        'medium': ['국민의힘', '더불어민주당', '대통령실', '야당', '여당', '아시아', '중국', '일본', '인도', '동남아시아', 'ASEAN', '아시아태평양'],
        'low': []
    },
    'world': {
        'high': ['우크라이나', '러시아', '전쟁', '위기', '가자', '이스라엘', '북한'],
        'medium': ['중국', '이란', '이스라엘', '가자', '중동', '유럽', '아시아', '아프리카', '중남미', '외교', '이민', '난민', '세계', '국제', '유엔', '나토', '분쟁', '군사', '군', '평화', '합의', '조약', '제재'],
        'low': []
    },
    'entertainment': {
        'high': ['아칼데미', '넷플릭스', '디즈니', '할리우드', '스포티파이', 'k팝', 'bts', '블랙핑크'],
        'medium': ['영화', '배우', '연예인', '음악', '앨범', '콘서트', '투어', '스트리밍', '흥행', '연극', '드라마', '시즌', '시즌 피날레', '가수', '밴드', '시상식', '레드카펫', '코미디', '공포', '게임', 'e스포츠', '유튜브', '틱톡', '인플루언서', '바이럴', '팟캐스트', '베스트셀러', '책', '텔레비전', '프로그램'],
        'low': []
    },
}

UI_STRINGS = {
    'subtitle': '편향 선택 | 통신사 및 기타 피드 | 지난 24시간',
    'how_it_works': '작동 방식',
    'privacy_text': '문맥 광고만, 추적 쿠키 없음.',
    'privacy_link': '개인정보',
    'got_it': '확인',
    'sources': '출처:',
    'center_default': '중립 출처 (기본)',
    'all_sources': '모든 출처',
    'center_only': '중립만',
    'left_center_only': '중도좌파만',
    'left_only': '좌파만',
    'right_only': '우파만',
    'clear_all': '모두 지우기',
    'sources_suffix': '출처',
    'time_ago': '{delta} 전',
    'source_count_one': '{count}개 출처',
    'source_count_two': '{count}개 출처',
    'source_count_few': '{count}개 출처',
    'source_count_many': '{count}개 출처',
    'source_count_other': '{count}개 출처',
    'covered_by_2': '2개 이상의 출처에서 보도된 뉴스',
    'paywall_title': '유료 사이트',
    'sources_label': '출처',
    'read_full': '전체 기사 읽기',
    'find_coverage': '보도 찾기',
    'search_related': '관련 보도 검색',
    'bias_rating': '편향 평가',
    'ago': '전',
    'show_stories': '표시',
    'stories': '건',
    'no_stories': '이 카테고리에 뉴스가 없습니다',
    'footer_copy': '뉴스 콘텐츠 © 해당 출판사. 헤드라인과 요약은 정보 제공 목적으로 공정 사용에 따라 사용됩니다.',
    'footer_sources': '출처:',
    'footer_and': '및',
    'footer_terms': '이용약관',
    'footer_privacy': '개인정보',
    'footer_about': '소개',
    'footer_how_briefs_work': '브리프 작동 방식',
    # Header translations
    'logo_tagline': '다양한 관점에서 보는 뉴스',
    'search_placeholder': '뉴스 검색...',
    'toggle_theme': '테마 전환',
    'filter_label': '필터:',
    # Bias filter buttons
    'filter_all': '전체',
    'filter_left': '좌파',
    'filter_left_center': '중도좌파',
    'filter_center': '중도',
    'filter_right_center': '중도우파',
    'filter_right': '우파',
    # Story card buttons
    'find_coverage_btn': '보도 찾기',
    'different_angle_btn': '다른 관점',
    'share_btn': '공유',
    'different_perspectives': '다른 시각',
    # Different Angle modal
    'different_angle_title': '다른 관점에서 보기',
    'original_label': '원본:',
    'loading_related': '관련 기사 로딩 중...',
    'no_related_stories': '관련 기사를 찾을 수 없습니다',
    'error_loading': '로딩 오류',
    # Share modal
    'share_story_title': '기사 공유',
    'share_on_x': 'X에서 공유',
    'share_facebook': 'Facebook에서 공유',
    'share_linkedin': 'LinkedIn에서 공유',
    'copy_link': '링크 복사',
    'copied': '복사됨!',
    'close': '닫기',
    'sources_btn': '출처',
    'select_all': '모두 선택',
    'apply': '적용',
    'no_sources_selected': '선택된 출처가 없습니다. 뉴스를 보려면 최소 한 개의 출처를 선택하세요.',
    'sources_selected': '{count}/{total} 출처',
    'ongoing_coverage': '진행 중인 보도',
    'most_covered_heading': '출처별 가장 많이 보도된 뉴스',
    'load_more_stories': '더 많은 기사 불러오기 ({loaded}/{total} 표시)',
    'read_coverage': '보도 읽기 →',
    'site_title': '24HourWire | 모든 각도에서 본 최신 뉴스',
    'footer_about_title': '24HourWire 소개',
    'footer_about_text': '정치적 스펙트럼 전체의 뉴스를 모아 전체 그림을 보여드립니다. 15분마다 업데이트됩니다.',
    'footer_contact': '문의',
    'footer_x': 'X에서',
    'footer_community': '커뮤니티',
    'footer_polls': '투표',
    'footer_legal': '법적 정보',
    'footer_terms_of_service': '서비스 약관',
    'footer_copyright_policy': '저작권 정책',
    'footer_news_copy': '뉴스 콘텐츠 © 해당 출판사.',
    'footer_rss_feeds': 'RSS 피드',
    'footer_admin_login': '관리자 로그인',
    'footer_logout': '로그아웃',
    'footer_privacy_policy': '개인정보 처리방침',
}

PAYWALLED_SOURCES = {
    '조선일보',
    '중앙일보',
    '동아일보',
}
