from django.urls import path

from . import pipeline_views, views

app_name = "leads"

urlpatterns = [
    path("", views.lead_list, name="list"),
    path("board/", views.pipeline_board, name="board"),
    path("new/", views.lead_create, name="create"),
    path("<int:pk>/", views.lead_detail, name="detail"),
    path("<int:pk>/edit/", views.lead_update, name="update"),
    path("<int:pk>/stage/", views.lead_move_stage, name="move_stage"),
    path("<int:pk>/note/", views.lead_add_note, name="add_note"),
    path("<int:pk>/reassign/", views.lead_reassign, name="reassign"),
    path("<int:pk>/quote/", views.lead_record_quote, name="record_quote"),
    # Owner: pipeline configuration
    path("pipelines/", pipeline_views.pipeline_list, name="pipelines"),
    path("pipelines/enable/", pipeline_views.pipeline_enable_preset, name="pipeline_enable"),
    path("pipelines/<int:pk>/", pipeline_views.pipeline_detail, name="pipeline_detail"),
    path("pipelines/<int:pk>/default/", pipeline_views.pipeline_set_default, name="pipeline_default"),
    path("pipelines/<int:pk>/toggle/", pipeline_views.pipeline_toggle_active, name="pipeline_toggle"),
    path("pipelines/<int:pk>/stages/add/", pipeline_views.stage_add, name="stage_add"),
    path("pipelines/<int:pk>/stages/<int:stage_pk>/", pipeline_views.stage_update, name="stage_update"),
]
