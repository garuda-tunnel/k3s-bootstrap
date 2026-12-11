"""Names that pytest consumes by convention and vulture's static scan cannot see used."""

pytestmark  # unused variable: module-level marker applied by pytest
restore_sshd_state  # unused function: fixture requested through usefixtures
fixture_controller_key  # unused function: pytest fixture registered under the name "controller_key"
fixture_child  # unused function: pytest fixture registered under the name "child"
fixture_apply_host  # unused function: pytest fixture registered under the name "apply_host"
fixture_chain_host  # unused function: pytest fixture registered under the name "chain_host"
sandbox  # executed by runpy in the disposable namespace subprocess
