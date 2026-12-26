"""Editor refusal signals shared by the task-assistant turn pipeline."""

MEDIA_EDIT_REFUSED = '无法访问原素材，这次修改未保存。请到设置核对素材目录后再试。'


def is_media_edit_refusal(detail):
    return (isinstance(detail, dict) and detail.get('error') == 'edit_media_authorization_rejected'
            and detail.get('submission_effect') == 'rejected')
