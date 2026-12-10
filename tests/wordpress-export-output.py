#!/usr/bin/env python3
"""Verify that the WordPress compatibility download does not buffer a large SQL file."""
import hashlib
from pathlib import Path
import subprocess
import tempfile


repo = Path(__file__).resolve().parents[1]
plugin = repo / 'wordpress/dirschl-backup-connector/dirschl-backup-connector.php'
fixture = r'''<?php
define('ABSPATH', __DIR__);
function register_activation_hook(...$args) {}
function add_action(...$args) {}
function add_filter(...$args) {}
require $argv[1];

$download = tmpfile();
$block = str_repeat("INSERT INTO wp_items VALUES (1);\n", 2048);
for ($i = 0; $i < 1024; $i++) {
    if (fwrite($download, $block) !== strlen($block)) {
        throw new RuntimeException('Could not write SQL fixture.');
    }
}
rewind($download);
$response = new stdClass();
$connector = new ReflectionClass(DirschlBackup\Connector::class);
foreach (['download' => $download, 'exportResponse' => $response] as $name => $value) {
    $connector->getProperty($name)->setValue(null, $value);
}
$request = new class {
    public function get_method() { return 'POST'; }
};

ob_start();
echo 'Unexpected output from an earlier hook.';
ob_start();
$served = DirschlBackup\Connector::serve(false, $response, $request);
if (!$served || is_resource($download) || ob_get_level() !== 0) {
    throw new RuntimeException('The SQL download did not clean up.');
}
fwrite(STDERR, (string) memory_get_peak_usage(true));
'''

with tempfile.TemporaryDirectory() as work, tempfile.TemporaryFile() as output:
    script = Path(work) / 'fixture.php'
    script.write_text(fixture)
    result = subprocess.run(['php', '-d', 'memory_limit=24M', '-d', 'output_buffering=4096',
                             str(script), str(plugin)], stdout=output, stderr=subprocess.PIPE)
    assert result.returncode == 0, result.stderr.decode(errors='replace')
    assert int(result.stderr) < 12 * 1024 * 1024, result.stderr

    block = b'INSERT INTO wp_items VALUES (1);\n' * 2048
    assert output.tell() == len(block) * 1024
    expected = hashlib.sha256()
    for _ in range(1024):
        expected.update(block)
    output.seek(0)
    actual = hashlib.sha256()
    while data := output.read(256 * 1024):
        actual.update(data)
    assert actual.digest() == expected.digest()

size_mib = len(block) * 1024 // (1024 * 1024)
print(f'{size_mib} MiB SQL bei 24 MiB PHP-Speicherlimit vollständig übertragen. SHA-256 stimmt.')
