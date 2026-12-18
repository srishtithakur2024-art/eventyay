import datetime as dt
from unittest.mock import patch

import bs4
import pytest
from django.test import Client
from django.utils import timezone
from django_scopes import scope, scopes_disabled

from eventyay.base.models import (
    Answer,
    Availability,
    QueuedMail,
    ReviewPhase,
    SpeakerProfile,
    SpeakerSocialLink,
    Submission,
    SubmissionStates,
    SubmissionType,
    TalkQuestion,
    TalkQuestionTarget,
    TalkQuestionVariant,
    Team,
    Track,
    User,
)
from eventyay.base.models.auth import StaffSession


@pytest.fixture
def talk_team(organizer, user):
    team = Team.objects.create(
        organizer=organizer,
        name='Programme',
        all_events=True,
        can_change_event_settings=True,
        can_change_submissions=True,
    )
    team.members.add(user)
    return team


@pytest.fixture
def orga_client(user, talk_team):
    client = Client()
    client.force_login(user)
    return client


@pytest.fixture
def reviewer_user():
    with scopes_disabled():
        return User.objects.create_user(
            email='reviewer@orga.org',
            password='reviewerpwd1!',
            fullname='Reviewer User',
        )


@pytest.fixture
def reviewer_team(organizer, reviewer_user):
    team = Team.objects.create(
        organizer=organizer,
        name='Reviewers',
        all_events=True,
        is_reviewer=True,
        force_hide_speaker_emails=True,
    )
    team.members.add(reviewer_user)
    return team


@pytest.fixture
def review_client(reviewer_user, reviewer_team):
    client = Client()
    client.force_login(reviewer_user)
    return client


@pytest.fixture
def admin_mode_user(staff_user):
    staff_user.is_administrator = False
    staff_user.save(update_fields=['is_administrator'])
    return staff_user


@pytest.fixture
def admin_mode_client(admin_mode_user):
    client = Client()
    client.force_login(admin_mode_user)
    session = client.session
    session.save()
    StaffSession.objects.create(user=admin_mode_user, session_key=session.session_key)
    return client


@pytest.fixture
def submission_type(event):
    with scope(event=event):
        return SubmissionType.objects.create(event=event, name='Talk')


@pytest.fixture
def speaker(event):
    user = User.objects.create_user(
        email='jane@speaker.org',
        password='speakerpwd1!',
        fullname='Jane Account',
    )
    with scope(event=event):
        SpeakerProfile.objects.create(
            user=user,
            event=event,
            display_name='Jane Speaker',
            biography='Speaker **biography** details.',
            job_title='Principal Engineer',
            organization='FOSSASIA',
            photo_source='Photo by Alice',
            photo_license='CC BY-SA 4.0',
        )
    return user


@pytest.fixture
def submission(event, submission_type, speaker):
    with scope(event=event):
        sub = Submission.objects.create(
            title='Opening Keynote',
            event=event,
            submission_type=submission_type,
            abstract='Abstract',
            content_locale='en',
            state=SubmissionStates.SUBMITTED,
        )
        sub.speakers.add(speaker)
        return sub


@pytest.mark.django_db
def test_speaker_view_is_readonly_and_never_builds_forms(orga_client, admin_mode_client, event, speaker, submission):
    with scope(event=event):
        event.cfp.fields['social_links'] = {'visibility': 'optional', 'public': True}
        event.cfp.save(update_fields=['fields'])
        view_url = speaker.event_profile(event).orga_urls.base

    def _raise_if_called(*args, **kwargs):
        raise AssertionError('Form or formset must not be instantiated on GET speakers.view')

    for active_client in (orga_client, admin_mode_client):
        with (
            patch('eventyay.person.forms.SpeakerProfileForm.__init__', side_effect=_raise_if_called),
            patch('eventyay.orga.forms.submission.SubmissionForm.__init__', side_effect=_raise_if_called),
            patch('eventyay.submission.forms.TalkQuestionsForm.__init__', side_effect=_raise_if_called),
            patch(
                'eventyay.person.social_link_mixin.build_speaker_social_links_formset',
                side_effect=_raise_if_called,
            ),
        ):
            response = active_client.get(view_url)

        assert response.status_code == 200
        doc = bs4.BeautifulSoup(response.content, 'html.parser')
        assert doc.select_one('#speaker-create-form') is None
        card = doc.select_one('.speaker-detail-card')
        assert card is not None
        assert card.select('input, textarea, select') == []
        assert doc.select_one('#page-content button[type="submit"]') is None


@pytest.mark.django_db
def test_speaker_view_bottom_right_buttons_order_and_permissions(
    orga_client, review_client, admin_mode_client, event, speaker, submission
):
    with scope(event=event):
        profile = speaker.event_profile(event)
        view_url = profile.orga_urls.base
        reset_url = profile.orga_urls.password_reset
        edit_url = profile.orga_urls.edit
        mail_url = f'{event.orga_urls.compose_mails_sessions}?speakers={speaker.code}'

    for active_client in (orga_client, admin_mode_client):
        response = active_client.get(view_url)
        assert response.status_code == 200
        doc = bs4.BeautifulSoup(response.content, 'html.parser')
        panel = doc.select_one('.submit-group.panel')
        assert panel is not None
        links = panel.select('a.btn')
        assert [a.get('href') for a in links] == [reset_url, mail_url, edit_url]
        assert [a.get_text(strip=True) for a in links] == ['Reset password', 'Send email', 'Edit']

    review_response = review_client.get(view_url)
    assert review_response.status_code == 200
    review_doc = bs4.BeautifulSoup(review_response.content, 'html.parser')
    assert review_doc.select_one(f'a[href="{reset_url}"]') is None
    assert review_doc.select_one(f'a[href="{mail_url}"]') is None
    assert review_doc.select_one(f'a[href="{edit_url}"]') is None
    assert review_doc.select_one('.submit-group.panel') is None


@pytest.mark.django_db
def test_speaker_view_rejects_post_and_edit_requires_permission(orga_client, review_client, event, submission_type):
    with scopes_disabled():
        other_speaker = User.objects.create_user(
            email='hidden@speaker.org',
            password='speakerpwd1!',
            fullname='Hidden Speaker',
        )
        visible_speaker = User.objects.create_user(
            email='visible@speaker.org',
            password='speakerpwd1!',
            fullname='Visible Speaker',
        )
    with scope(event=event):
        deleted_sub = Submission.objects.create(
            title='Deleted Talk',
            event=event,
            submission_type=submission_type,
            abstract='Abstract',
            content_locale='en',
            state=SubmissionStates.DELETED,
        )
        deleted_sub.speakers.add(other_speaker)
        deleted_sub.deleted = True
        deleted_sub.save()
        visible_sub = Submission.objects.create(
            title='Visible Talk',
            event=event,
            submission_type=submission_type,
            abstract='Abstract',
            content_locale='en',
            state=SubmissionStates.SUBMITTED,
        )
        visible_sub.speakers.add(visible_speaker)
        visible_profile = SpeakerProfile.objects.create(
            user=visible_speaker, event=event, display_name='Visible Speaker'
        )
        hidden_profile = SpeakerProfile.objects.create(user=other_speaker, event=event, display_name='Hidden Speaker')

    assert orga_client.post(visible_profile.orga_urls.base, data={'fullname': 'Changed'}).status_code == 405
    assert review_client.post(visible_profile.orga_urls.base, data={'fullname': 'Changed'}).status_code == 405
    assert review_client.post(hidden_profile.orga_urls.base, data={'fullname': 'Changed'}).status_code == 404
    assert review_client.get(visible_profile.orga_urls.edit).status_code == 404
    assert review_client.post(visible_profile.orga_urls.edit, data={'fullname': 'Changed'}).status_code == 404


@pytest.mark.django_db
def test_speaker_edit_cancel_and_save_flow(orga_client, event, speaker, submission):
    with scope(event=event):
        profile = speaker.event_profile(event)
        view_url = profile.orga_urls.base
        edit_url = profile.orga_urls.edit

    edit_response = orga_client.get(edit_url)
    assert edit_response.status_code == 200
    doc = bs4.BeautifulSoup(edit_response.content, 'html.parser')
    assert doc.select_one('#speaker-create-form') is not None
    assert doc.select_one('input[name="fullname"]')['value'] == 'Jane Speaker'
    assert doc.select_one('input[name="email"]')['value'] == 'jane@speaker.org'
    cancel_link = doc.select_one(f'.submit-group.panel a.btn-outline-info[href="{view_url}"]')
    assert cancel_link is not None
    assert cancel_link.get_text(strip=True) == 'Cancel'

    cancel_response = orga_client.get(cancel_link['href'])
    assert cancel_response.status_code == 200
    with scope(event=event):
        profile.refresh_from_db()
        assert profile.display_name == 'Jane Speaker'

    save_response = orga_client.post(
        edit_url,
        data={
            'fullname': 'Jane Updated',
            'email': speaker.email,
            'biography': 'Updated biography text',
            'job_title': 'Staff Engineer',
            'organization': 'Updated Org',
        },
        follow=True,
    )
    assert save_response.status_code == 200
    assert save_response.request['PATH_INFO'] == view_url
    body = save_response.content.decode()
    assert 'Jane Updated' in body
    assert 'Updated biography text' in body
    assert 'Staff Engineer' in body
    assert 'Updated Org' in body


@pytest.mark.django_db
def test_speaker_view_field_parity_cfp_flags_and_removed_profile(
    orga_client, review_client, event, speaker, submission
):
    with scope(event=event):
        event.cfp.fields['social_links'] = {'visibility': 'optional', 'public': True}
        event.cfp.fields['availabilities'] = {'visibility': 'optional', 'public': False}
        event.cfp.save(update_fields=['fields'])
        profile = speaker.event_profile(event)
        SpeakerSocialLink.objects.create(
            profile=profile,
            network='github',
            url='https://github.com/janespeaker',
        )
        Availability.objects.create(
            event=event,
            person=profile,
            start=event.date_from,
            end=event.date_from + dt.timedelta(hours=2),
        )
        visible_q = TalkQuestion.objects.create(
            event=event,
            question='Dietary requirements',
            variant=TalkQuestionVariant.STRING,
            target=TalkQuestionTarget.SPEAKER,
            is_visible_to_reviewers=True,
        )
        Answer.objects.create(question=visible_q, person=speaker, answer='Vegan')
        mail = QueuedMail.objects.create(
            event=event,
            subject='Welcome speaker',
            text='See you soon',
            sent=timezone.now(),
        )
        mail.to_users.add(speaker)
        view_url = profile.orga_urls.base

    orga_body = orga_client.get(view_url).content.decode()
    for expected in (
        'Jane Speaker',
        'jane@speaker.org',
        'Speaker',
        'Principal Engineer',
        'FOSSASIA',
        'Photo by Alice',
        'CC BY-SA 4.0',
        'https://github.com/janespeaker',
        'Availabilities',
        'Vegan',
        'Opening Keynote',
        'Welcome speaker',
    ):
        assert expected in orga_body

    review_body = review_client.get(view_url).content.decode()
    assert 'Jane Speaker' in review_body
    assert 'Vegan' in review_body
    assert 'jane@speaker.org' not in review_body
    assert 'Welcome speaker' not in review_body

    # Respect disabled CfP fields on read-only view just like SpeakerProfileForm.
    with scope(event=event):
        event.cfp.fields['biography'] = {'visibility': 'do_not_ask', 'public': True}
        event.cfp.fields['social_links'] = {'visibility': 'do_not_ask', 'public': True}
        event.cfp.fields['availabilities'] = {'visibility': 'do_not_ask', 'public': False}
        event.cfp.save(update_fields=['fields'])

    disabled_body = orga_client.get(view_url).content.decode()
    assert 'https://github.com/janespeaker' not in disabled_body
    assert 'Availabilities' not in disabled_body
    assert 'Speaker biography details.' not in disabled_body

    # Removed profile must not expose stale profile details.
    with scope(event=event):
        profile.removed_at = timezone.now()
        profile.save(update_fields=['removed_at'])
    removed_body = orga_client.get(view_url).content.decode()
    assert 'Principal Engineer' not in removed_body
    assert 'Photo by Alice' not in removed_body


@pytest.mark.django_db
def test_reviewer_with_extra_permission_cannot_see_hidden_speaker_answers(
    organizer, orga_client, event, speaker, submission
):
    with scopes_disabled():
        reviewer_user = User.objects.create_user(
            email='reviewer-orders@orga.org',
            password='reviewerpwd1!',
            fullname='Reviewer With Orders',
        )
    team = Team.objects.create(
        organizer=organizer,
        name='Reviewers With Extra Perm',
        all_events=True,
        is_reviewer=True,
        can_change_event_settings=True,
    )
    team.members.add(reviewer_user)
    reviewer_client = Client()
    reviewer_client.force_login(reviewer_user)

    with scope(event=event):
        private_q = TalkQuestion.objects.create(
            event=event,
            question='Private phone',
            variant=TalkQuestionVariant.STRING,
            target=TalkQuestionTarget.SPEAKER,
            is_visible_to_reviewers=False,
        )
        public_q = TalkQuestion.objects.create(
            event=event,
            question='Dietary note',
            variant=TalkQuestionVariant.STRING,
            target=TalkQuestionTarget.SPEAKER,
            is_visible_to_reviewers=True,
        )
        Answer.objects.create(question=private_q, person=speaker, answer='+1-555-SECRET')
        Answer.objects.create(question=public_q, person=speaker, answer='Vegetarian')
        view_url = speaker.event_profile(event).orga_urls.base

    reviewer_res = reviewer_client.get(view_url)
    assert reviewer_res.status_code == 200
    reviewer_body = reviewer_res.content.decode()
    assert 'Vegetarian' in reviewer_body
    assert '+1-555-SECRET' not in reviewer_body

    orga_res = orga_client.get(view_url)
    assert orga_res.status_code == 200
    orga_body = orga_res.content.decode()
    assert 'Vegetarian' in orga_body
    assert '+1-555-SECRET' in orga_body


@pytest.mark.django_db
def test_speaker_proposals_respect_track_limits_and_render_state_badges(
    organizer, orga_client, event, speaker, submission_type
):
    with scopes_disabled():
        track_reviewer = User.objects.create_user(
            email='track-reviewer@orga.org',
            password='reviewerpwd1!',
            fullname='Track Reviewer',
        )
    team = Team.objects.create(
        organizer=organizer,
        name='Track Reviewers',
        all_events=True,
        is_reviewer=True,
        can_change_event_settings=True,
    )
    team.members.add(track_reviewer)

    with scope(event=event):
        allowed_track = Track.objects.create(event=event, name='Allowed Track', color='#00aa00')
        hidden_track = Track.objects.create(event=event, name='Hidden Track', color='#aa0000')
        team.limit_tracks.add(allowed_track)
        ReviewPhase.objects.create(event=event, name='Active Review', is_active=True, can_review=True)

        allowed_sub = Submission.objects.create(
            title='Allowed Pending Proposal',
            event=event,
            submission_type=submission_type,
            track=allowed_track,
            state=SubmissionStates.SUBMITTED,
            pending_state=SubmissionStates.ACCEPTED,
            content_locale='en',
        )
        allowed_sub.speakers.add(speaker)
        hidden_sub = Submission.objects.create(
            title='Hidden Track Proposal',
            event=event,
            submission_type=submission_type,
            track=hidden_track,
            state=SubmissionStates.SUBMITTED,
            content_locale='en',
        )
        hidden_sub.speakers.add(speaker)
        view_url = speaker.event_profile(event).orga_urls.base

    reviewer_client = Client()
    reviewer_client.force_login(track_reviewer)
    response = reviewer_client.get(view_url)
    assert response.status_code == 200
    doc = bs4.BeautifulSoup(response.content, 'html.parser')
    text = doc.get_text()
    assert '(1 proposal)' in text
    assert 'Allowed Pending Proposal' in text
    assert 'Hidden Track Proposal' not in text
    proposals_alert = doc.select_one('.alert.alert-info')
    assert proposals_alert is not None
    alert_text = proposals_alert.get_text()
    assert 'submitted' in alert_text.lower()
    assert 'pending' in alert_text.lower()
    assert 'accepted' in alert_text.lower()

    orga_text = orga_client.get(view_url).content.decode()
    assert 'Allowed Pending Proposal' in orga_text
    assert 'Hidden Track Proposal' in orga_text


@pytest.mark.django_db
def test_speaker_links_across_orga_views_and_sidebar_active_state(
    orga_client, review_client, event, speaker, submission
):
    with scope(event=event):
        profile = speaker.event_profile(event)
        view_url = profile.orga_urls.base
        edit_url = profile.orga_urls.edit
        sub_speakers_url = submission.orga_urls.speakers

    speakers_list_doc = bs4.BeautifulSoup(orga_client.get(event.orga_urls.speakers).content, 'html.parser')
    assert speakers_list_doc.select_one(f'td.speaker-list-name-cell a[href="{view_url}"]') is not None

    submissions_list_doc = bs4.BeautifulSoup(orga_client.get(event.orga_urls.submissions).content, 'html.parser')
    assert submissions_list_doc.select_one(f'a[href="{view_url}"]') is not None

    sub_speakers_doc = bs4.BeautifulSoup(orga_client.get(sub_speakers_url).content, 'html.parser')
    assert sub_speakers_doc.select_one(f'.speaker-detail-card h3 a[href="{view_url}"]') is not None
    assert sub_speakers_doc.select_one(f'.speaker-detail-card a[href="{edit_url}"]') is not None

    review_sub_doc = bs4.BeautifulSoup(review_client.get(sub_speakers_url).content, 'html.parser')
    assert review_sub_doc.select_one(f'.speaker-detail-card h3 a[href="{view_url}"]') is not None
    assert review_sub_doc.select_one(f'.speaker-detail-card a[href="{edit_url}"]') is None

    edit_doc = bs4.BeautifulSoup(orga_client.get(edit_url).content, 'html.parser')
    assert edit_doc.select_one(f'a.nav-link.active[href="{event.orga_urls.speakers}"]') is not None
