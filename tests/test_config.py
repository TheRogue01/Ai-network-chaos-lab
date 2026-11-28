import config


def test_host_is_loopback():
    assert config.HOST == "127.0.0.1"


def test_ports_are_unique():
    ports = [
        config.TCP_SERVER_PORT,
        config.UDP_SERVER_PORT,
        config.CHAOS_PROXY_TCP_PORT,
        config.CHAOS_PROXY_UDP_PORT,
    ]
    assert len(ports) == len(set(ports))


def test_data_dirs_exist():
    assert config.DATA_DIR.exists()
    assert config.REPORTS_DIR.exists()
