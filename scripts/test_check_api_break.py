#! /usr/bin/env python3
"""
Unit tests for check_api_break.py.

Exercises the schema-diffing logic (collect_names, find_mutations, and the
message/enum/field removal detection used by main()) against small in-memory
XML fixtures, so regressions in wire-breaking-change detection are caught in
CI instead of relying on manual testing against real PRs.
"""
import importlib.util
import os
import unittest

_MODULE_PATH = os.path.join(os.path.dirname(__file__), "check_api_break.py")
_spec = importlib.util.spec_from_file_location("check_api_break", _MODULE_PATH)
check_api_break = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_api_break)

parse_xml = check_api_break.parse_xml
collect_names = check_api_break.collect_names
find_mutations = check_api_break.find_mutations
find_added_wire_fields = check_api_break.find_added_wire_fields
MessageKey = check_api_break.MessageKey
EnumKey = check_api_break.EnumKey
FieldKey = check_api_break.FieldKey
EnumEntryKey = check_api_break.EnumEntryKey


BASE_XML = """<mavlink>
<enums>
<enum name="MY_ENUM">
  <entry name="MY_ENUM_A" value="1"/>
  <entry name="MY_ENUM_B" value="2"/>
</enum>
</enums>
<messages>
<message id="10" name="MY_MSG">
  <field type="uint8_t" name="foo">desc</field>
</message>
</messages>
</mavlink>"""


# A message shaped like the real ones that carry extensions (e.g. RAW_IMU in
# common.xml): two ordinary fields, then <extensions/>, then two extension
# fields of different types, so their order is visible in the payload layout.
EXT_XML = """<mavlink>
<enums>
</enums>
<messages>
<message id="27" name="EXT_MSG">
  <field type="uint64_t" name="time_usec">Timestamp.</field>
  <field type="int16_t" name="xacc">X acceleration.</field>
  <extensions/>
  <field type="uint8_t" name="id">Id.</field>
  <field type="int16_t" name="temperature">Temperature.</field>
</message>
</messages>
</mavlink>"""


def mutations_between(old_xml: str, new_xml: str):
    old_names, old_attrs = collect_names(parse_xml(old_xml))
    new_names, new_attrs = collect_names(parse_xml(new_xml))
    return find_mutations(old_names, new_names, old_attrs, new_attrs)


def additions_between(old_xml: str, new_xml: str):
    """Replicate main()'s wire-breaking-addition check."""
    old_names, _ = collect_names(parse_xml(old_xml))
    new_names, new_attrs = collect_names(parse_xml(new_xml))
    return find_added_wire_fields(old_names, new_names, new_attrs)


def removed_between(old_xml: str, new_xml: str):
    """Replicate main()'s removal-candidate logic (non-WIP names missing in new)."""
    old_names, _ = collect_names(parse_xml(old_xml))
    new_names, _ = collect_names(parse_xml(new_xml))
    removed = [n for n in old_names if n not in new_names]
    return [r for r in removed if not old_names.get(r)]


class FindMutationsTests(unittest.TestCase):
    def test_field_type_change_detected(self):
        new_xml = BASE_XML.replace('type="uint8_t" name="foo"', 'type="uint16_t" name="foo"')
        mutations = mutations_between(BASE_XML, new_xml)
        self.assertEqual(mutations, ["field MY_MSG.foo (type: uint8_t -> uint16_t)"])

    def test_message_id_change_detected(self):
        new_xml = BASE_XML.replace('id="10" name="MY_MSG"', 'id="99" name="MY_MSG"')
        mutations = mutations_between(BASE_XML, new_xml)
        self.assertEqual(mutations, ["message MY_MSG (id: 10 -> 99)"])

    def test_enum_value_change_detected(self):
        new_xml = BASE_XML.replace('name="MY_ENUM_B" value="2"', 'name="MY_ENUM_B" value="999"')
        mutations = mutations_between(BASE_XML, new_xml)
        self.assertEqual(mutations, ["enum entry MY_ENUM.MY_ENUM_B (value: 2 -> 999)"])

    def test_rename_is_not_a_mutation(self):
        new_xml = BASE_XML.replace('name="foo"', 'name="bar"')
        self.assertEqual(mutations_between(BASE_XML, new_xml), [])

    def test_no_change_yields_no_mutations(self):
        self.assertEqual(mutations_between(BASE_XML, BASE_XML), [])

    def test_wip_field_type_change_is_skipped(self):
        old_xml = BASE_XML.replace(
            '<field type="uint8_t" name="foo">desc</field>',
            '<field type="uint8_t" name="foo">desc<wip/></field>',
        )
        new_xml = old_xml.replace('type="uint8_t" name="foo"', 'type="uint16_t" name="foo"')
        self.assertEqual(mutations_between(old_xml, new_xml), [])

    def test_wip_only_in_new_is_also_skipped(self):
        new_xml = BASE_XML.replace('type="uint8_t" name="foo"', 'type="uint16_t" name="foo"')
        new_xml = new_xml.replace(
            '<field type="uint16_t" name="foo">desc</field>',
            '<field type="uint16_t" name="foo">desc<wip/></field>',
        )
        self.assertEqual(mutations_between(BASE_XML, new_xml), [])

    def test_enum_value_made_implicit_is_a_known_false_negative(self):
        # Known limitation (see PR #2531 review): removing an explicit value=
        # (making the entry auto-numbered) is currently NOT detected as a
        # mutation. This test documents today's behavior so a future fix to
        # handle auto-numbering intentionally updates this test rather than
        # silently changing behavior.
        new_xml = BASE_XML.replace(' value="2"', '')
        self.assertEqual(mutations_between(BASE_XML, new_xml), [])


class ExtensionFieldOrderTests(unittest.TestCase):
    """Extension fields are not reordered when a message is serialized, so their
    XML order is part of the wire format. Fields before <extensions/> are sorted
    by size by the generator, so their XML order is not."""

    def test_extension_field_reorder_detected(self):
        new_xml = EXT_XML.replace(
            '  <field type="uint8_t" name="id">Id.</field>\n'
            '  <field type="int16_t" name="temperature">Temperature.</field>',
            '  <field type="int16_t" name="temperature">Temperature.</field>\n'
            '  <field type="uint8_t" name="id">Id.</field>',
        )
        self.assertEqual(
            sorted(mutations_between(EXT_XML, new_xml)),
            [
                "field EXT_MSG.id (extension_index: 0 -> 1)",
                "field EXT_MSG.temperature (extension_index: 1 -> 0)",
            ],
        )

    def test_appending_an_extension_field_is_not_a_mutation(self):
        # Appending to the end is the supported way to extend a message and
        # must stay silent, otherwise the check blocks the one change it is
        # meant to allow.
        new_xml = EXT_XML.replace(
            '  <field type="int16_t" name="temperature">Temperature.</field>',
            '  <field type="int16_t" name="temperature">Temperature.</field>\n'
            '  <field type="uint32_t" name="added_later">Added later.</field>',
        )
        self.assertEqual(mutations_between(EXT_XML, new_xml), [])

    def test_non_extension_field_reorder_is_not_a_mutation(self):
        new_xml = EXT_XML.replace(
            '  <field type="uint64_t" name="time_usec">Timestamp.</field>\n'
            '  <field type="int16_t" name="xacc">X acceleration.</field>',
            '  <field type="int16_t" name="xacc">X acceleration.</field>\n'
            '  <field type="uint64_t" name="time_usec">Timestamp.</field>',
        )
        self.assertEqual(mutations_between(EXT_XML, new_xml), [])

    def test_extension_index_recorded_only_after_the_marker(self):
        _names, attrs = collect_names(parse_xml(EXT_XML))
        msg = MessageKey(message_name="EXT_MSG")
        before = attrs[FieldKey(message=msg, field_name="time_usec")]
        after = attrs[FieldKey(message=msg, field_name="id")]
        self.assertNotIn("extension_index", before)
        self.assertEqual(after["extension_index"], 0)

    def test_message_without_extensions_is_unaffected(self):
        _names, attrs = collect_names(parse_xml(BASE_XML))
        field = attrs[FieldKey(message=MessageKey(message_name="MY_MSG"), field_name="foo")]
        self.assertNotIn("extension_index", field)
        self.assertEqual(field["type"], "uint8_t")

    def test_extension_field_type_change_still_detected(self):
        new_xml = EXT_XML.replace('type="uint8_t" name="id"', 'type="uint16_t" name="id"')
        self.assertEqual(
            mutations_between(EXT_XML, new_xml),
            ["field EXT_MSG.id (type: uint8_t -> uint16_t)"],
        )


# Shaped like ATTITUDE in common.xml: a uint32_t followed by several floats.
# uint32_t and float are both 4 bytes, so the generator puts them in one size
# class and their relative XML order survives into the payload.
SAME_SIZE_XML = """<mavlink>
<enums>
</enums>
<messages>
<message id="30" name="SS_MSG">
  <field type="uint32_t" name="time_boot_ms">Timestamp.</field>
  <field type="float" name="roll">Roll.</field>
  <field type="float" name="pitch">Pitch.</field>
  <field type="uint8_t" name="flags">Flags.</field>
</message>
</messages>
</mavlink>"""


class SameSizeFieldOrderTests(unittest.TestCase):
    """The generator sorts pre-extension fields by size with a STABLE sort, so
    two fields of the same size keep their XML order in the payload. Swapping
    them changes the byte layout and CRC_EXTRA, which every peer rejects."""

    def test_swapping_two_same_size_fields_is_detected(self):
        new_xml = SAME_SIZE_XML.replace(
            '  <field type="float" name="roll">Roll.</field>\n'
            '  <field type="float" name="pitch">Pitch.</field>',
            '  <field type="float" name="pitch">Pitch.</field>\n'
            '  <field type="float" name="roll">Roll.</field>',
        )
        self.assertEqual(
            sorted(mutations_between(SAME_SIZE_XML, new_xml)),
            [
                "field SS_MSG.pitch (size_group_index: 2 -> 1)",
                "field SS_MSG.roll (size_group_index: 1 -> 2)",
            ],
        )

    def test_reorder_across_size_classes_stays_silent(self):
        # The generator re-sorts these relative to each other regardless of XML
        # order, so moving the uint8_t above the floats changes nothing on the
        # wire and must not be reported.
        new_xml = SAME_SIZE_XML.replace(
            '  <field type="float" name="roll">Roll.</field>\n'
            '  <field type="float" name="pitch">Pitch.</field>\n'
            '  <field type="uint8_t" name="flags">Flags.</field>',
            '  <field type="uint8_t" name="flags">Flags.</field>\n'
            '  <field type="float" name="roll">Roll.</field>\n'
            '  <field type="float" name="pitch">Pitch.</field>',
        )
        self.assertEqual(mutations_between(SAME_SIZE_XML, new_xml), [])

    def test_size_class_is_byte_width_not_type_name(self):
        _names, attrs = collect_names(parse_xml(SAME_SIZE_XML))
        msg = MessageKey(message_name="SS_MSG")

        def index_of(field_name):
            return attrs[FieldKey(message=msg, field_name=field_name)]["size_group_index"]

        # uint32_t and float share the 4-byte class and are numbered together.
        self.assertEqual(index_of("time_boot_ms"), 0)
        self.assertEqual(index_of("roll"), 1)
        self.assertEqual(index_of("pitch"), 2)
        # The uint8_t is in its own class, so it restarts at 0.
        self.assertEqual(index_of("flags"), 0)

    def test_arrays_group_by_element_type_not_total_size(self):
        # mavparse sorts on type_length, the ELEMENT size, so uint8_t[16] sorts
        # with the 1-byte fields. Grouping by total size would separate these.
        xml = SAME_SIZE_XML.replace(
            '  <field type="uint8_t" name="flags">Flags.</field>',
            '  <field type="uint8_t" name="flags">Flags.</field>\n'
            '  <field type="uint8_t[16]" name="callsign">Callsign.</field>',
        )
        _names, attrs = collect_names(parse_xml(xml))
        msg = MessageKey(message_name="SS_MSG")
        self.assertEqual(attrs[FieldKey(message=msg, field_name="flags")]["size_group_index"], 0)
        self.assertEqual(attrs[FieldKey(message=msg, field_name="callsign")]["size_group_index"], 1)

    def test_extension_fields_get_no_size_group_index(self):
        # Extension fields are never reordered, so extension_index already pins
        # them exactly; a size class on top would report the same move twice.
        _names, attrs = collect_names(parse_xml(EXT_XML))
        msg = MessageKey(message_name="EXT_MSG")
        self.assertNotIn("size_group_index", attrs[FieldKey(message=msg, field_name="id")])
        self.assertEqual(
            attrs[FieldKey(message=msg, field_name="time_usec")]["size_group_index"], 0
        )

    def test_unknown_type_raises(self):
        # A field with no known size cannot be given a position, so a reorder
        # involving it would pass unnoticed. Fail instead of skipping it.
        xml = SAME_SIZE_XML.replace('type="uint8_t" name="flags"', 'type="mystery_t" name="flags"')
        with self.assertRaisesRegex(ValueError, r"SS_MSG\.flags has unknown type 'mystery_t'"):
            collect_names(parse_xml(xml))

    def test_missing_type_raises(self):
        xml = SAME_SIZE_XML.replace('type="uint8_t" name="flags"', 'name="flags"')
        with self.assertRaisesRegex(ValueError, r"SS_MSG\.flags has no type attribute"):
            collect_names(parse_xml(xml))

    def test_every_bad_field_is_reported_at_once(self):
        # One CI round should be enough to see all of them.
        xml = SAME_SIZE_XML.replace('type="uint8_t" name="flags"', 'type="mystery_t" name="flags"')
        xml = xml.replace('type="float" name="roll"', 'name="roll"')
        with self.assertRaises(ValueError) as ctx:
            collect_names(parse_xml(xml))
        self.assertEqual(
            str(ctx.exception),
            "Field SS_MSG.roll has no type attribute; "
            "Field SS_MSG.flags has unknown type 'mystery_t'",
        )

    def test_unknown_extension_field_type_is_not_checked(self):
        # Extension fields are ordered by XML position, not size, so their
        # type is never looked up here.
        xml = EXT_XML.replace('type="uint8_t" name="id"', 'type="mystery_t" name="id"')
        _names, attrs = collect_names(parse_xml(xml))
        field = attrs[FieldKey(message=MessageKey(message_name="EXT_MSG"), field_name="id")]
        self.assertEqual(field["type"], "mystery_t")

    def test_appending_a_field_does_not_shift_existing_indices(self):
        # Adding a field at the end of its size class leaves every existing
        # field where it was, so a pure addition stays silent here.
        new_xml = SAME_SIZE_XML.replace(
            '  <field type="uint8_t" name="flags">Flags.</field>',
            '  <field type="uint8_t" name="flags">Flags.</field>\n'
            '  <field type="uint8_t" name="extra">Extra.</field>',
        )
        self.assertEqual(mutations_between(SAME_SIZE_XML, new_xml), [])


class RemovalDetectionTests(unittest.TestCase):
    def test_message_removal_detected(self):
        new_xml = "<mavlink><enums></enums><messages></messages></mavlink>"
        removed = removed_between(BASE_XML, new_xml)
        self.assertIn(MessageKey(message_name="MY_MSG"), removed)
        self.assertIn(EnumKey(enum_name="MY_ENUM"), removed)

    def test_field_removal_within_surviving_message_detected(self):
        new_xml = BASE_XML.replace(
            '<field type="uint8_t" name="foo">desc</field>', ""
        )
        removed = removed_between(BASE_XML, new_xml)
        self.assertIn(FieldKey(message=MessageKey(message_name="MY_MSG"), field_name="foo"), removed)

    def test_enum_entry_removal_detected(self):
        new_xml = BASE_XML.replace('<entry name="MY_ENUM_B" value="2"/>', "")
        removed = removed_between(BASE_XML, new_xml)
        self.assertIn(
            EnumEntryKey(enum=EnumKey(enum_name="MY_ENUM"), entry_name="MY_ENUM_B"), removed
        )

    def test_wip_removal_is_not_a_breaking_candidate(self):
        old_xml = BASE_XML.replace(
            '<field type="uint8_t" name="foo">desc</field>',
            '<field type="uint8_t" name="foo">desc<wip/></field>',
        )
        new_xml = old_xml.replace(
            '<field type="uint8_t" name="foo">desc<wip/></field>', ""
        )
        removed = removed_between(old_xml, new_xml)
        self.assertNotIn(FieldKey(message=MessageKey(message_name="MY_MSG"), field_name="foo"), removed)


class AddedWireFieldTests(unittest.TestCase):
    """A field added ahead of <extensions/> changes CRC_EXTRA, so peers built
    against the old definition drop the message. Adding one after the marker is
    the supported way to grow a released message and must stay silent."""

    def test_field_added_before_extensions_is_detected(self):
        new_xml = EXT_XML.replace(
            "  <extensions/>",
            """  <field type="uint8_t" name="added">Added.</field>
  <extensions/>""",
        )
        self.assertEqual(additions_between(EXT_XML, new_xml), ["field EXT_MSG.added"])

    def test_appending_before_the_marker_is_still_detected(self):
        """The new field goes last in its size class, so no existing field's
        size_group_index moves. This is the case the index comparison alone
        cannot see."""
        new_xml = EXT_XML.replace(
            """  <field type="int16_t" name="xacc">X acceleration.</field>""",
            """  <field type="int16_t" name="xacc">X acceleration.</field>
  <field type="int16_t" name="yacc">Y acceleration.</field>""",
        )
        self.assertEqual(mutations_between(EXT_XML, new_xml), [])
        self.assertEqual(additions_between(EXT_XML, new_xml), ["field EXT_MSG.yacc"])

    def test_appending_an_extension_field_is_not_an_addition(self):
        new_xml = EXT_XML.replace(
            """  <field type="int16_t" name="temperature">Temperature.</field>""",
            """  <field type="int16_t" name="temperature">Temperature.</field>
  <field type="uint8_t" name="tail">Tail.</field>""",
        )
        self.assertEqual(additions_between(EXT_XML, new_xml), [])

    def test_field_of_a_brand_new_message_is_not_an_addition(self):
        new_xml = EXT_XML.replace(
            "</messages>",
            """<message id="28" name="NEW_MSG">
  <field type="uint8_t" name="fresh">Fresh.</field>
</message>
</messages>""",
        )
        self.assertEqual(additions_between(EXT_XML, new_xml), [])

    def test_wip_field_addition_is_skipped(self):
        new_xml = EXT_XML.replace(
            "  <extensions/>",
            """  <field type="uint8_t" name="added">Added.<wip/></field>
  <extensions/>""",
        )
        self.assertEqual(additions_between(EXT_XML, new_xml), [])

    def test_addition_to_a_message_leaving_wip_is_skipped(self):
        old_xml = EXT_XML.replace(
            """<message id="27" name="EXT_MSG">""",
            """<message id="27" name="EXT_MSG"><wip/>""",
        )
        new_xml = EXT_XML.replace(
            "  <extensions/>",
            """  <field type="uint8_t" name="added">Added.</field>
  <extensions/>""",
        )
        self.assertEqual(additions_between(old_xml, new_xml), [])

    def test_unknown_type_before_the_marker_is_not_passed_silently(self):
        """collect_names() refuses a field it cannot size, so an added field
        with a bad type fails the check rather than slipping through."""
        new_xml = EXT_XML.replace(
            "  <extensions/>",
            """  <field type="nonsense_t" name="added">Added.</field>
  <extensions/>""",
        )
        with self.assertRaisesRegex(ValueError, r"EXT_MSG\.added has unknown type 'nonsense_t'"):
            additions_between(EXT_XML, new_xml)

    def test_message_with_no_extensions_marker_still_reports(self):
        new_xml = BASE_XML.replace(
            """  <field type="uint8_t" name="foo">desc</field>""",
            """  <field type="uint8_t" name="foo">desc</field>
  <field type="uint8_t" name="bar">desc</field>""",
        )
        self.assertEqual(additions_between(BASE_XML, new_xml), ["field MY_MSG.bar"])

    def test_additions_alone_still_ask_for_confirmation(self):
        comment = check_api_break.build_removal_comment(
            {}, {}, {"common.xml": ["field MY_MSG.bar"]}, {"other.xml": ["new revision: bad"]}
        )
        confirm = comment.index("please confirm")
        self.assertLess(comment.index("Added field MY_MSG.bar"), confirm)
        self.assertLess(confirm, comment.index("Could not check these files"))

    def test_no_change_yields_no_additions(self):
        self.assertEqual(additions_between(EXT_XML, EXT_XML), [])

    def test_moving_an_existing_field_across_the_marker_is_not_an_addition(self):
        """That move is a mutation of a field that already existed; counting it
        here as well would report the same break twice."""
        new_xml = EXT_XML.replace(
            """  <field type="int16_t" name="xacc">X acceleration.</field>
  <extensions/>""",
            """  <extensions/>
  <field type="int16_t" name="xacc">X acceleration.</field>""",
        )
        self.assertEqual(additions_between(EXT_XML, new_xml), [])
        self.assertNotEqual(mutations_between(EXT_XML, new_xml), [])

    def test_rename_reports_both_the_removal_and_the_new_field(self):
        new_xml = EXT_XML.replace('name="xacc"', 'name="xaccel"')
        self.assertEqual(additions_between(EXT_XML, new_xml), ["field EXT_MSG.xaccel"])
        self.assertIn(
            FieldKey(message=MessageKey(message_name="EXT_MSG"), field_name="xacc"),
            removed_between(EXT_XML, new_xml),
        )


class BaseCommitTests(unittest.TestCase):
    """Covers get_base_commit()'s three tiers: --base override, the CI event
    payload (authoritative, must error rather than guess on failure), and the
    local best-effort ref cascade.

    Every test that can reach the cascade neutralizes GITHUB_EVENT_PATH and
    mocks subprocess.run, because these tests run inside this repo's own
    GitHub Actions job: without that, a real GITHUB_EVENT_PATH would make the
    CI-event tier intercept the call, and a real `git fetch` would hit the
    network for real remotes (origin/upstream) that exist in this repo.
    """

    # Neutralizes ambient CI env vars so cascade-focused tests behave the same
    # locally and when this suite runs inside the project's own CI job.
    _NO_CI_ENV = {"GITHUB_EVENT_PATH": "", "GITHUB_EVENT_NAME": "", "GITHUB_BASE_REF": ""}

    def test_override_is_attempted_first(self):
        from unittest.mock import patch
        import subprocess

        def fake_check_output(cmd, **kwargs):
            if cmd[:3] == ["git", "merge-base", "custom-branch"]:
                return "abc1234\n"
            raise subprocess.CalledProcessError(1, cmd)

        with patch("subprocess.check_output", side_effect=fake_check_output):
            res = check_api_break.get_base_commit("custom-branch")
            self.assertEqual(res, "abc1234")

    def test_override_that_does_not_resolve_raises(self):
        from unittest.mock import patch
        import subprocess

        with patch("subprocess.check_output", side_effect=subprocess.CalledProcessError(1, [])):
            with self.assertRaises(RuntimeError):
                check_api_break.get_base_commit("no-such-ref")

    def test_upstream_master_fallback_when_origin_master_missing(self):
        from unittest.mock import patch
        import subprocess

        def fake_check_output(cmd, **kwargs):
            if cmd[:3] == ["git", "merge-base", "upstream/master"]:
                return "fedcba9\n"
            raise subprocess.CalledProcessError(128, cmd)

        with patch.dict(os.environ, self._NO_CI_ENV), \
             patch("subprocess.check_output", side_effect=fake_check_output), \
             patch("subprocess.run"):
            res = check_api_break.get_base_commit()
            self.assertEqual(res, "fedcba9")

    def test_env_var_base_ref_respected(self):
        from unittest.mock import patch
        import subprocess

        def fake_check_output(cmd, **kwargs):
            if cmd[:3] == ["git", "merge-base", "pr-target"]:
                return "1122334\n"
            raise subprocess.CalledProcessError(1, cmd)

        env = dict(self._NO_CI_ENV, MAVLINK_BASE_REF="pr-target")
        with patch.dict(os.environ, env), \
             patch("subprocess.check_output", side_effect=fake_check_output), \
             patch("subprocess.run"):
            res = check_api_break.get_base_commit()
            self.assertEqual(res, "1122334")

    def test_env_var_qualified_forms_preferred_over_bare_name(self):
        # A locally-checked-out branch of the same name as env_base shouldn't
        # win over the remote-qualified forms - those are more likely fresh.
        from unittest.mock import patch
        import subprocess

        def fake_check_output(cmd, **kwargs):
            if cmd[:3] == ["git", "merge-base", "upstream/pr-target"]:
                return "9988776\n"
            if cmd[:3] == ["git", "merge-base", "pr-target"]:
                return "0000000\n"  # a stale local branch - should lose
            raise subprocess.CalledProcessError(1, cmd)

        env = dict(self._NO_CI_ENV, MAVLINK_BASE_REF="pr-target")
        with patch.dict(os.environ, env), \
             patch("subprocess.check_output", side_effect=fake_check_output), \
             patch("subprocess.run"):
            res = check_api_break.get_base_commit()
            self.assertEqual(res, "9988776")

    def test_ci_pull_request_base_sha_takes_priority(self):
        from unittest.mock import patch
        import json
        import subprocess
        import tempfile

        def fake_check_output(cmd, **kwargs):
            if cmd[:3] == ["git", "merge-base", "cafebabe"]:
                return "cafebabe\n"
            raise subprocess.CalledProcessError(1, cmd)

        with tempfile.TemporaryDirectory() as tmp:
            event_path = os.path.join(tmp, "event.json")
            with open(event_path, "w", encoding="utf-8") as f:
                json.dump({"pull_request": {"base": {"sha": "cafebabe"}}}, f)

            env = {
                "GITHUB_EVENT_PATH": event_path,
                "GITHUB_EVENT_NAME": "pull_request",
                # Should be ignored: the CI event payload outranks it.
                "MAVLINK_BASE_REF": "should-be-ignored",
            }
            with patch.dict(os.environ, env), \
                 patch("subprocess.check_output", side_effect=fake_check_output):
                res = check_api_break.get_base_commit()
                self.assertEqual(res, "cafebabe")

    def test_ci_pull_request_uses_the_base_side_of_the_test_merge(self):
        # CI checks out a merge of the PR head into the current base branch,
        # while pull_request.base.sha can be older. Diffing from the older
        # commit reports other PRs' changes as this PR's.
        from unittest.mock import patch
        import json
        import subprocess
        import tempfile

        def fake_check_output(cmd, **kwargs):
            if cmd[:2] == ["git", "rev-list"]:
                return "3333333 2222222 1111111\n"
            if cmd[:3] == ["git", "merge-base", "2222222"]:
                return "2222222\n"
            raise subprocess.CalledProcessError(1, cmd)

        with tempfile.TemporaryDirectory() as tmp:
            event_path = os.path.join(tmp, "event.json")
            with open(event_path, "w", encoding="utf-8") as f:
                json.dump({"pull_request": {"base": {"sha": "0000aaa"}, "head": {"sha": "1111111"}}}, f)

            env = {"GITHUB_EVENT_PATH": event_path, "GITHUB_EVENT_NAME": "pull_request"}
            with patch.dict(os.environ, env), \
                 patch("subprocess.check_output", side_effect=fake_check_output):
                res = check_api_break.get_base_commit()
                self.assertEqual(res, "2222222")

    def test_ci_pull_request_head_checkout_keeps_the_payload_base(self):
        # HEAD is the PR head itself here and happens to be a merge commit,
        # so its first parent is not the base branch.
        from unittest.mock import patch
        import json
        import subprocess
        import tempfile

        def fake_check_output(cmd, **kwargs):
            if cmd[:2] == ["git", "rev-list"]:
                return "1111111 4444444 5555555\n"
            if cmd[:3] == ["git", "merge-base", "0000aaa"]:
                return "0000aaa\n"
            raise subprocess.CalledProcessError(1, cmd)

        with tempfile.TemporaryDirectory() as tmp:
            event_path = os.path.join(tmp, "event.json")
            with open(event_path, "w", encoding="utf-8") as f:
                json.dump({"pull_request": {"base": {"sha": "0000aaa"}, "head": {"sha": "1111111"}}}, f)

            env = {"GITHUB_EVENT_PATH": event_path, "GITHUB_EVENT_NAME": "pull_request"}
            with patch.dict(os.environ, env), \
                 patch("subprocess.check_output", side_effect=fake_check_output):
                res = check_api_break.get_base_commit()
                self.assertEqual(res, "0000aaa")

    def test_ci_push_before_sha_used(self):
        from unittest.mock import patch
        import json
        import subprocess
        import tempfile

        def fake_check_output(cmd, **kwargs):
            if cmd[:3] == ["git", "merge-base", "1122334455"]:
                return "1122334455\n"
            raise subprocess.CalledProcessError(1, cmd)

        with tempfile.TemporaryDirectory() as tmp:
            event_path = os.path.join(tmp, "event.json")
            with open(event_path, "w", encoding="utf-8") as f:
                json.dump({"before": "1122334455"}, f)

            env = {"GITHUB_EVENT_PATH": event_path, "GITHUB_EVENT_NAME": "push"}
            with patch.dict(os.environ, env), \
                 patch("subprocess.check_output", side_effect=fake_check_output):
                res = check_api_break.get_base_commit()
                self.assertEqual(res, "1122334455")

    def test_ci_pull_request_missing_base_sha_raises(self):
        from unittest.mock import patch
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            event_path = os.path.join(tmp, "event.json")
            with open(event_path, "w", encoding="utf-8") as f:
                json.dump({"pull_request": {"base": {}}}, f)

            env = {"GITHUB_EVENT_PATH": event_path, "GITHUB_EVENT_NAME": "pull_request"}
            with patch.dict(os.environ, env):
                with self.assertRaises(RuntimeError):
                    check_api_break.get_base_commit()

    def test_ci_push_zero_before_raises(self):
        from unittest.mock import patch
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            event_path = os.path.join(tmp, "event.json")
            with open(event_path, "w", encoding="utf-8") as f:
                json.dump({"before": "0" * 40}, f)

            env = {"GITHUB_EVENT_PATH": event_path, "GITHUB_EVENT_NAME": "push"}
            with patch.dict(os.environ, env):
                with self.assertRaises(RuntimeError):
                    check_api_break.get_base_commit()

    def test_ci_event_sha_unreachable_raises_instead_of_guessing(self):
        # Simulates a too-shallow checkout: the event's base sha exists but
        # isn't in local history. This must error, not silently fall through
        # to the local cascade - that's the whole point of the CI tier.
        from unittest.mock import patch
        import json
        import subprocess
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            event_path = os.path.join(tmp, "event.json")
            with open(event_path, "w", encoding="utf-8") as f:
                json.dump({"pull_request": {"base": {"sha": "deadbeef"}}}, f)

            env = {"GITHUB_EVENT_PATH": event_path, "GITHUB_EVENT_NAME": "pull_request"}
            with patch.dict(os.environ, env), \
                 patch("subprocess.check_output", side_effect=subprocess.CalledProcessError(128, [])):
                with self.assertRaises(RuntimeError):
                    check_api_break.get_base_commit()

    def test_workflow_dispatch_has_no_event_base_falls_through_to_cascade(self):
        from unittest.mock import patch
        import json
        import subprocess
        import tempfile

        def fake_check_output(cmd, **kwargs):
            if cmd[:3] == ["git", "merge-base", "upstream/master"]:
                return "abcdef1\n"
            raise subprocess.CalledProcessError(1, cmd)

        with tempfile.TemporaryDirectory() as tmp:
            event_path = os.path.join(tmp, "event.json")
            with open(event_path, "w", encoding="utf-8") as f:
                json.dump({"inputs": {}}, f)

            env = {"GITHUB_EVENT_PATH": event_path, "GITHUB_EVENT_NAME": "workflow_dispatch"}
            with patch.dict(os.environ, env), \
                 patch("subprocess.check_output", side_effect=fake_check_output), \
                 patch("subprocess.run"):
                res = check_api_break.get_base_commit()
                self.assertEqual(res, "abcdef1")

    def test_main_passes_base_arg_to_get_base_commit(self):
        from unittest.mock import patch

        with patch("sys.argv", ["check_api_break.py", "--base", "custom-ref"]), \
             patch.object(check_api_break, "get_base_commit", return_value="deadbeef") as mock_get_base, \
             patch.object(check_api_break, "get_changed_xml_files", return_value=[]):
            check_api_break.main()
            mock_get_base.assert_called_once_with("custom-ref")


class MainRemovedFileTests(unittest.TestCase):
    def test_file_removed_since_base_is_reported_not_crashed(self):
        # A whole XML file present at `base` but deleted by HEAD used to crash
        # main() with an unhandled FileNotFoundError (open() on the no-longer
        # -existing path wasn't covered by the CalledProcessError handler
        # around the `git show base:file` read). It should be skipped and
        # reported instead, consistent with how a brand-new file is skipped.
        from unittest.mock import patch
        import io
        import contextlib
        import subprocess

        def fake_check_output(cmd, **kwargs):
            if cmd[:2] == ["git", "show"]:
                return "<mavlink><enums></enums></mavlink>"
            raise subprocess.CalledProcessError(1, cmd)

        stdout = io.StringIO()
        with patch("sys.argv", ["check_api_break.py"]), \
             patch.object(check_api_break, "get_base_commit", return_value="deadbeef"), \
             patch.object(check_api_break, "get_changed_xml_files", return_value=["removed_dialect.xml"]), \
             patch("subprocess.check_output", side_effect=fake_check_output), \
             contextlib.redirect_stdout(stdout):
            check_api_break.main()  # must not raise

        self.assertIn("Skipped removed_dialect.xml: removed since base.", stdout.getvalue())


class MainUncheckedFileTests(unittest.TestCase):
    """A file collect_names() cannot read must fail the run without stopping
    the check of the other changed files."""

    BAD_TYPE_XML = SAME_SIZE_XML.replace('type="uint8_t" name="flags"', 'type="unit8_t" name="flags"')
    OTHER_XML = EXT_XML.replace('name="EXT_MSG"', 'name="OTHER_MSG"')

    def run_main(self, base_files, new_files):
        """Run main() with `base_files` as the base revision and `new_files`
        as the working tree, returning (exit code, stdout, comment body).
        File contents may be str (written as UTF-8) or raw bytes."""
        from unittest.mock import patch
        import contextlib
        import io
        import subprocess
        import tempfile

        def fake_check_output(cmd, **kwargs):
            if cmd[:2] == ["git", "show"]:
                content = base_files[cmd[2].split(":", 1)[1]]
                return content if isinstance(content, bytes) else content.encode()
            raise subprocess.CalledProcessError(1, cmd)

        comments = []
        stdout = io.StringIO()
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            for name, content in new_files.items():
                if isinstance(content, str):
                    content = content.encode()
                with open(os.path.join(tmp, name), "wb") as f:
                    f.write(content)
            os.chdir(tmp)
            try:
                with patch("sys.argv", ["check_api_break.py"]), \
                     patch.object(check_api_break, "get_base_commit", return_value="deadbeef"), \
                     patch.object(check_api_break, "get_changed_xml_files", return_value=sorted(new_files)), \
                     patch.object(check_api_break, "write_pr_comment_artifact", side_effect=comments.append), \
                     patch("subprocess.check_output", side_effect=fake_check_output), \
                     contextlib.redirect_stdout(stdout):
                    try:
                        check_api_break.main()
                        code = 0
                    except SystemExit as exc:
                        code = exc.code
            finally:
                os.chdir(cwd)
        return code, stdout.getvalue(), comments[0] if comments else None

    def test_unreadable_base_does_not_hide_a_break_in_another_file(self):
        code, out, comment = self.run_main(
            base_files={"a.xml": self.BAD_TYPE_XML, "b.xml": self.OTHER_XML},
            new_files={
                "a.xml": self.BAD_TYPE_XML.replace("Flags.", "Flag bits."),
                "b.xml": self.OTHER_XML.replace('  <field type="int16_t" name="xacc">X acceleration.</field>\n', ""),
            },
        )
        self.assertEqual(code, 1)
        self.assertIn("Could not check a.xml:", out)
        self.assertIn("base revision deadbeef: Field SS_MSG.flags has unknown type 'unit8_t'", out)
        self.assertIn("Removed field OTHER_MSG.xacc", out)
        self.assertIn("Could not check these files", comment)
        self.assertIn("- `a.xml`", comment)

    def test_unreadable_new_revision_is_reported_as_such(self):
        code, out, comment = self.run_main(
            base_files={"a.xml": SAME_SIZE_XML},
            new_files={"a.xml": self.BAD_TYPE_XML},
        )
        self.assertEqual(code, 1)
        self.assertIn("new revision: Field SS_MSG.flags has unknown type 'unit8_t'", out)
        self.assertIn("fix the type in the xml", out.lower())
        self.assertNotIn("base revision", out)
        self.assertNotIn("please confirm", comment)

    def test_fixing_a_bad_base_type_is_not_told_to_fix_it(self):
        code, out, _comment = self.run_main(
            base_files={"a.xml": self.BAD_TYPE_XML},
            new_files={"a.xml": SAME_SIZE_XML},
        )
        self.assertEqual(code, 1)
        self.assertIn("base revision deadbeef: Field SS_MSG.flags has unknown type 'unit8_t'", out)
        self.assertNotIn("fix the type", out.lower())

    def test_malformed_xml_does_not_hide_a_break_in_another_file(self):
        code, out, comment = self.run_main(
            base_files={"a.xml": BASE_XML, "b.xml": self.OTHER_XML},
            new_files={
                "a.xml": BASE_XML.replace("</message>", "</msg>"),
                "b.xml": self.OTHER_XML.replace('  <field type="int16_t" name="xacc">X acceleration.</field>\n', ""),
            },
        )
        self.assertEqual(code, 1)
        # The parser's own wording varies with the libxml2 version, so only
        # check that the new revision of a.xml is the one reported.
        self.assertRegex(out, r"Could not check a\.xml:\n - new revision: \S")
        self.assertNotIn("fix the type", out.lower())
        self.assertIn("Removed field OTHER_MSG.xacc", out)
        self.assertIn("- `a.xml`", comment)

    def test_bad_utf8_is_reported_as_unreadable(self):
        code, out, comment = self.run_main(
            base_files={"a.xml": BASE_XML},
            new_files={"a.xml": BASE_XML.replace(">desc<", ">d\xe9sc<").encode("latin-1")},
        )
        self.assertEqual(code, 1)
        self.assertRegex(out, r"Could not check a\.xml:\n - new revision: \S")
        self.assertIn("- `a.xml`", comment)

    def test_confirm_line_comes_before_the_unchecked_files(self):
        _code, _out, comment = self.run_main(
            base_files={"a.xml": SAME_SIZE_XML, "b.xml": self.OTHER_XML},
            new_files={
                "a.xml": self.BAD_TYPE_XML,
                "b.xml": self.OTHER_XML.replace('type="int16_t" name="xacc"', 'type="int32_t" name="xacc"'),
            },
        )
        confirm = comment.index("please confirm")
        self.assertLess(comment.index("Detected wire-breaking attribute mutations"), confirm)
        self.assertLess(confirm, comment.index("Could not check these files"))


class NumericAttributeTests(unittest.TestCase):
    """value= and id= are numbers. Rewriting one in a different notation leaves
    the wire format identical, so it must not be reported as a break, while a
    genuine change to the number still must be."""

    # Shaped after MLRS_RADIO_LINK_STATS_FLAGS in storm32.xml, which is one of
    # the enums that already writes its values in hex.
    HEX_XML = """<mavlink>
<enums>
<enum name="HEX_ENUM">
  <entry name="HEX_ENUM_A" value="0x0001"/>
  <entry name="HEX_ENUM_B" value="0x0040"/>
</enum>
</enums>
<messages>
<message id="27" name="HEX_MSG">
  <field type="uint8_t" name="foo">desc</field>
</message>
</messages>
</mavlink>"""

    def test_hex_rewritten_as_decimal_is_not_a_mutation(self):
        new_xml = self.HEX_XML.replace('value="0x0040"', 'value="64"')
        self.assertEqual(mutations_between(self.HEX_XML, new_xml), [])

    def test_hex_zero_padding_change_is_not_a_mutation(self):
        new_xml = self.HEX_XML.replace('value="0x0001"', 'value="0x1"')
        self.assertEqual(mutations_between(self.HEX_XML, new_xml), [])

    def test_message_id_notation_change_is_not_a_mutation(self):
        new_xml = self.HEX_XML.replace('id="27"', 'id="0x1B"')
        self.assertEqual(mutations_between(self.HEX_XML, new_xml), [])

    def test_real_value_change_still_detected_across_notations(self):
        # The report keeps the spellings as written, which is what a reviewer
        # needs to see, rather than the normalized integers.
        new_xml = self.HEX_XML.replace('value="0x0040"', 'value="65"')
        self.assertEqual(
            mutations_between(self.HEX_XML, new_xml),
            ["enum entry HEX_ENUM.HEX_ENUM_B (value: 0x0040 -> 65)"],
        )

    def test_real_value_change_within_hex_still_detected(self):
        new_xml = self.HEX_XML.replace('value="0x0040"', 'value="0x0080"')
        self.assertEqual(
            mutations_between(self.HEX_XML, new_xml),
            ["enum entry HEX_ENUM.HEX_ENUM_B (value: 0x0040 -> 0x0080)"],
        )

    def test_field_type_is_compared_as_text_not_as_a_number(self):
        # type= is a name, so it must never go through numeric normalization.
        new_xml = self.HEX_XML.replace('type="uint8_t"', 'type="uint16_t"')
        self.assertEqual(
            mutations_between(self.HEX_XML, new_xml),
            ["field HEX_MSG.foo (type: uint8_t -> uint16_t)"],
        )

    def test_as_number_parses_the_notations_that_appear_in_definitions(self):
        as_number = check_api_break.as_number
        self.assertEqual(as_number("0x0040"), 64)
        self.assertEqual(as_number("0X40"), 64)
        self.assertEqual(as_number("64"), 64)
        self.assertEqual(as_number("007"), 7)   # base 0 rejects this, base 10 does not
        self.assertEqual(as_number(" 64 "), 64)
        self.assertEqual(as_number("-1"), -1)

    def test_as_number_returns_none_for_things_that_are_not_numbers(self):
        as_number = check_api_break.as_number
        self.assertIsNone(as_number(None))
        self.assertIsNone(as_number(""))
        self.assertIsNone(as_number("uint8_t"))
        self.assertIsNone(as_number("1e3"))

    def test_non_numeric_attribute_values_fall_back_to_text_comparison(self):
        # If a value= is ever written as something unparsable, the check must
        # keep its old string behavior rather than silently treating the pair
        # as equal.
        self.assertTrue(check_api_break.attr_changed("value", "TBD", "TBD_LATER"))
        self.assertFalse(check_api_break.attr_changed("value", "TBD", "TBD"))


if __name__ == "__main__":
    unittest.main()


