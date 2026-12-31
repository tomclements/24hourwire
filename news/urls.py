from django.urls import path
from django.contrib.auth.decorators import login_required, user_passes_test
from . import views
from .views_dashboard import dashboard_view
from .feeds import GlobalFeed, LanguageFeed, CategoryFeed, JSONFeedView

urlpatterns = [
    path('healthz', views.healthz, name='healthz'),
    path('robots.txt', views.robots_txt, name='robots_txt'),
    path('', views.home, name='home'),
    path('about/', views.about_view, name='about'),
    path('contact/', views.contact_view, name='contact'),
    path('terms/', views.terms_view, name='terms'),
    path('privacy/', views.privacy_view, name='privacy'),
    path('copyright/', views.copyright_view, name='copyright'),
    path('dashboard/', user_passes_test(views.is_staff_or_superuser, login_url='/login/')(dashboard_view), name='dashboard'),
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),
    path('different-angle/<int:story_id>/', views.different_angle, name='different_angle'),
    path('go/<str:token>/', views.branded_redirect, name='branded_redirect'),
    path('story/<int:story_id>/', views.story_share, name='story_share'),
    path('briefs/', views.briefs_index, name='briefs_index'),
    path('brief/<int:brief_id>/<slug:slug>/', views.brief_detail, name='brief_detail'),
    # RSS Feeds
    path('feed/', GlobalFeed(), name='feed_global'),
    path('feed/<str:language>/', LanguageFeed(), name='feed_language'),
    path('feed/<str:language>/<str:category>/', CategoryFeed(), name='feed_category'),
    # JSON Feeds
    path('feed.json', JSONFeedView.as_view(), name='feed_json_global'),
    path('feed/<str:language>.json', JSONFeedView.as_view(), name='feed_json_language'),
    path('feed/<str:language>/<str:category>.json', JSONFeedView.as_view(), name='feed_json_category'),
    # Feeds listing page
    path('search/', views.search_stories, name='search'),
    path('feeds/', views.feeds_view, name='feeds'),
    # Sitemaps
    path('sitemap.xml', views.sitemap, name='sitemap'),
    path('news-sitemap.xml', views.news_sitemap, name='news_sitemap'),
    # Embeddable widget
    path('widget.js', views.widget_js, name='widget_js'),
    # Analytics dashboard
    path('analytics/', views.analytics_dashboard, name='analytics_dashboard'),
    path('analytics/visit/', views.visit_beacon, name='visit_beacon'),
    path('analytics/book-click/', views.track_book_click, name='track_book_click'),
    path('analytics/product-click/', views.track_product_click, name='track_product_click'),
    # Topic hubs (evergreen landing pages)
    path('topic/<str:slug>/', views.topic_detail, name='topic_detail'),
    # Polls
    path('poll/<int:poll_id>/', views.poll_detail, name='poll_detail'),
    path('poll/<int:poll_id>/vote/', views.poll_vote_api, name='poll_vote_api'),
    path('polls/', views.polls_list, name='polls_list'),
    path('polls/archive/', views.polls_archive, name='polls_archive'),
    path('polls/manage/', user_passes_test(views.is_staff_or_superuser, login_url='/login/')(views.polls_manage), name='polls_manage'),
    # API
    path('api/stories/', views.load_more_stories, name='load_more_stories'),
]
