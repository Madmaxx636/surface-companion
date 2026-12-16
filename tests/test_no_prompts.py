from surface_companion import sysfs


def test_tests_cannot_ask_for_a_password():
    for argv in (["systemctl", "start", "--no-block", "surface-companion-update.service"], ["pkexec", "true"],
                 ["sudo", "true"]):
        r = sysfs.run(argv)
        assert r.returncode in (1, 127) and not r.stderr, argv
