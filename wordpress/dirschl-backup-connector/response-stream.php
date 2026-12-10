<?php

namespace DirschlBackup;

final class ResponseStream {
    private $encoder = null;

    public static function headers(\WP_REST_Request $request): array {
        $accept = $request->get_header('accept_encoding');
        if (function_exists('deflate_init') && is_string($accept) && trim(strtolower($accept)) === 'gzip') {
            return ['Content-Encoding' => 'gzip', 'Vary' => 'Accept-Encoding'];
        }
        return [];
    }

    public function __construct(\WP_REST_Response $response) {
        if (($response->get_headers()['Content-Encoding'] ?? '') === 'gzip') {
            $this->encoder = deflate_init(ZLIB_ENCODING_GZIP, ['level' => 3]);
            if ($this->encoder === false) {
                throw new \RuntimeException('Der gzip-Stream konnte nicht gestartet werden.');
            }
        }
    }

    public function write(string $bytes): void {
        if ($this->encoder === null) {
            echo $bytes;
            return;
        }
        $block = deflate_add($this->encoder, $bytes, ZLIB_NO_FLUSH);
        if ($block === false) {
            throw new \RuntimeException('Der gzip-Stream konnte nicht geschrieben werden.');
        }
        echo $block;
    }

    public function finish(): void {
        if ($this->encoder !== null) {
            $final = deflate_add($this->encoder, '', ZLIB_FINISH);
            if ($final === false) {
                throw new \RuntimeException('Der gzip-Stream konnte nicht abgeschlossen werden.');
            }
            echo $final;
        }
    }
}
