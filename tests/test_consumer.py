import unittest
from unittest.mock import patch
from munch import Munch
from tests.base import MessageTestCase
from fedora_review_service.config import config
from fedora_review_service.messages.copr import Copr
from fedora_review_service.consumer import (
    handle_copr_message,
    handle_bugzilla_message,
    check_unretirement,
    drop_name_conflict_for_unretirement,
)
from fedora_review_service.database import create_db, Ticket, Build, Message, session, Base, engine


class TestConsumer(MessageTestCase):
    def setUp(self):
        super().setUp()
        create_db()

    def tearDown(self):
        session.rollback()
        for tbl in reversed(Base.metadata.sorted_tables):
            session.execute(tbl.delete())

    @patch("fedora_review_service.consumer.submit_to_copr")
    def test_handle_bugzilla_message(self, submit_to_copr):
        submit_to_copr.return_value = 123

        message = self.get_message("bugzilla-contributor-srpm-update.json")
        handle_bugzilla_message(message)

        msgobj = session.query(Message).one()
        assert msgobj.done is True
        assert msgobj.topic == "org.fedoraproject.prod.bugzilla.bug.update"

        ticket = session.query(Ticket).one()
        assert ticket.rhbz_id == 2120131
        assert ticket.owner == "ales.astone@gmail.com"

        build = session.query(Build).one()
        assert build.copr_build_id == 123
        assert build.bugzilla_message_id == msgobj.id
        assert build.ticket_id == 1
        assert build.spec_url.endswith("libgbinder.spec")
        assert build.srpm_url.endswith("libgbinder-1.1.29-1.fc38.src.rpm")

    @patch("fedora_review_service.consumer.submit_to_copr")
    @patch("fedora_review_service.consumer.submit_bugzilla_comment")
    @patch("fedora_review_service.consumer.upload_bugzilla_patch")
    @patch("fedora_review_service.consumer.get_bug")
    def test_handle_copr_message(self, get_bug, upload_bugzilla_patch,
                                 submit_bugzilla_comment, submit_to_copr):
        config["copr_owner"] = "frostyx"
        submit_to_copr.return_value = 5069760
        message = self.get_message("bugzilla-contributor-srpm-update.json")
        handle_bugzilla_message(message)

        # And now handle the corresponding Copr message
        message = self.get_message("copr-review-build-end.json")
        get_bug.return_value = Munch(
            id=Copr(message).rhbz_number,
            url=None,
        )
        handle_copr_message(message)

        msgobj = session.query(Message).order_by(Message.id.desc()).first()
        assert msgobj.topic == "org.fedoraproject.prod.copr.build.end"

        build = session.query(Build).one()
        assert build.copr_message_id == msgobj.id

        # TODO We are waiting for JSON support in fedora-review to implement these
        assert build.status is None
        assert build.issues is None


class TestCheckUnretirement(unittest.TestCase):
    def test_whiteboard_set(self):
        assert check_unretirement(Munch(whiteboard="Unretirement")) is True
        assert check_unretirement(Munch(whiteboard="  unretirement  ")) is True

    def test_whiteboard_other(self):
        assert check_unretirement(Munch(whiteboard="")) is False
        assert check_unretirement(Munch(whiteboard="AutomationTriaged")) is False

    def test_whiteboard_missing(self):
        assert check_unretirement(Munch()) is False


class TestDropNameConflictForUnretirement(unittest.TestCase):
    def report(self):
        return {
            "issues": [
                {"name": "CheckLicensInDoc", "note": "License file"},
                {"name": "CheckNoNameConflict", "note": "Already exists"},
            ]
        }

    def issue_names(self, report):
        return [issue["name"] for issue in report["issues"]]

    def test_dropped_for_unretirement(self):
        report = self.report()
        drop_name_conflict_for_unretirement(
            report, Munch(whiteboard="Unretirement"))
        assert self.issue_names(report) == ["CheckLicensInDoc"]

    def test_kept_for_regular_review(self):
        report = self.report()
        drop_name_conflict_for_unretirement(report, Munch(whiteboard=""))
        assert "CheckNoNameConflict" in self.issue_names(report)

    def test_falsy_report_does_not_raise(self):
        drop_name_conflict_for_unretirement(
            None, Munch(whiteboard="Unretirement"))
        drop_name_conflict_for_unretirement(
            {}, Munch(whiteboard="Unretirement"))

    def test_report_without_issues_key(self):
        report = {"results": {}}
        drop_name_conflict_for_unretirement(
            report, Munch(whiteboard="Unretirement"))
        assert report["issues"] == []
