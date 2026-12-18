<?php
/**
 * TraceBox PHP / WordPress / Laravel micro-SDK (single file, zero dependencies, PHP 8.0+).
 *
 * Usage:
 *   require_once __DIR__ . '/tracebox.php';
 *   TraceBox::init([
 *       'url'         => 'https://tracebox.example.com',
 *       'api_key'     => 'tbx_YOUR_SERVER_KEY',
 *       'environment' => 'production',
 *       'release'     => '1.0.0',
 *   ]);
 *   TraceBox::installHandlers();
 */

declare(strict_types=1);

final class TraceBox
{
    private const SDK_USER_AGENT = 'tracebox-php/0.9.2';
    private const REDACTED = '[REDACTED]';
    private const SENSITIVE_KEYS = [
        'password', 'passwd', 'pwd', 'secret', 'token', 'authorization',
        'cookie', 'set-cookie', 'api_key', 'apikey', 'x-api-key',
        'private_key', 'access_key', 'client_secret', 'dsn',
    ];

    private static string $ingestUrl = '';
    private static string $apiKey = '';
    private static string $environment = 'production';
    private static ?string $release = null;
    private static float $timeout = 2.5;
    private static int $maxRetries = 1;
    private static bool $initialized = false;
    /** @var array<string, mixed>|null */
    private static ?array $userContext = null;
    /** @var array<string, string> */
    private static array $globalTags = [];

    /**
     * @param array{url:string,api_key:string,environment?:string,release?:?string,timeout?:float,max_retries?:int} $options
     */
    public static function init(array $options): void
    {
        $url = rtrim(trim((string)($options['url'] ?? '')), '/');
        $key = trim((string)($options['api_key'] ?? ''));
        if ($url === '' || $key === '') {
            self::$initialized = false;
            return;
        }
        self::$ingestUrl = $url . '/api/v1/ingest';
        self::$apiKey = $key;
        self::$environment = (string)($options['environment'] ?? 'production');
        self::$release = isset($options['release']) ? (string)$options['release'] : null;
        self::$timeout = (float)($options['timeout'] ?? 2.5);
        self::$maxRetries = max(0, (int)($options['max_retries'] ?? 1));
        self::$initialized = true;
    }

    /** @param array<string, mixed>|null $user */
    public static function setUser(?array $user): void
    {
        self::$userContext = $user;
    }

    /** @param array<string, string> $tags */
    public static function setTags(array $tags): void
    {
        foreach ($tags as $k => $v) {
            self::$globalTags[(string)$k] = (string)$v;
        }
    }

    public static function installHandlers(): void
    {
        $prevExceptionHandler = set_exception_handler(null);
        set_exception_handler(static function (Throwable $e) use ($prevExceptionHandler): void {
            self::captureException($e);
            if ($prevExceptionHandler !== null) {
                $prevExceptionHandler($e);
            }
        });

        $prevErrorHandler = set_error_handler(null);
        set_error_handler(static function (int $severity, string $message, string $file = '', int $line = 0) use ($prevErrorHandler): bool {
            if (!(error_reporting() & $severity)) {
                return false;
            }
            self::captureException(new ErrorException($message, 0, $severity, $file, $line));
            if ($prevErrorHandler !== null) {
                return (bool)$prevErrorHandler($severity, $message, $file, $line);
            }
            return false;
        });

        register_shutdown_function(static function (): void {
            $err = error_get_last();
            if ($err && in_array($err['type'], [E_ERROR, E_PARSE, E_CORE_ERROR, E_COMPILE_ERROR], true)) {
                self::captureException(
                    new ErrorException($err['message'], 0, $err['type'], $err['file'], $err['line']),
                    ['level' => 'fatal']
                );
            }
        });
    }

    /** @param array<string, mixed> $context */
    public static function captureException(Throwable $exc, array $context = []): ?string
    {
        if (!self::$initialized) {
            return null;
        }

        $frames = [];
        foreach (array_reverse($exc->getTrace()) as $frame) {
            $file = (string)($frame['file'] ?? '<internal>');
            $frames[] = [
                'filename' => $file,
                'function' => (string)($frame['function'] ?? '<anonymous>'),
                'lineno' => isset($frame['line']) ? (int)$frame['line'] : null,
                'in_app' => !str_contains($file, '/vendor/') && !str_contains($file, '\\vendor\\'),
            ];
        }
        $frames[] = [
            'filename' => $exc->getFile(),
            'function' => '<throw>',
            'lineno' => $exc->getLine(),
            'in_app' => !str_contains($exc->getFile(), '/vendor/'),
        ];

        $eventId = self::uuid4();
        $payload = [
            'event_id' => $eventId,
            'timestamp' => gmdate('c'),
            'level' => (string)($context['level'] ?? 'error'),
            'environment' => self::$environment,
            'release' => self::$release,
            'platform' => 'php',
            'exception_type' => get_class($exc),
            'message' => $exc->getMessage() ?: get_class($exc),
            'stacktrace' => array_slice($frames, -40),
            'request' => self::buildRequestContext(),
            'user' => $context['user'] ?? self::$userContext,
            'tags' => array_merge(self::$globalTags, (array)($context['tags'] ?? [])),
            'extra' => $context['extra'] ?? null,
        ];

        self::send($payload);
        return $eventId;
    }

    /** @param array<string, mixed> $context */
    public static function captureMessage(string $message, string $level = 'info', array $context = []): ?string
    {
        if (!self::$initialized) {
            return null;
        }
        $eventId = self::uuid4();
        $payload = [
            'event_id' => $eventId,
            'timestamp' => gmdate('c'),
            'level' => $level,
            'environment' => self::$environment,
            'release' => self::$release,
            'platform' => 'php',
            'exception_type' => null,
            'message' => $message,
            'request' => self::buildRequestContext(),
            'user' => $context['user'] ?? self::$userContext,
            'tags' => array_merge(self::$globalTags, (array)($context['tags'] ?? [])),
            'extra' => $context['extra'] ?? null,
        ];
        self::send($payload);
        return $eventId;
    }

    private static function scrubString(string $val): string
    {
        $patterns = [
            '/-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----/i' => self::REDACTED,
            '/\b(Bearer|Basic|Token)\s+[A-Za-z0-9\-._~+\/]+=*/i' => '$1 ' . self::REDACTED,
            '/\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b/' => self::REDACTED,
            '/\btbx_[A-Za-z0-9\-_]{16,}\b/' => self::REDACTED,
            '/\b\d{8,11}:AA[A-Za-z0-9_-]{28,}\b/' => self::REDACTED,
            '/\b(?:GOCSPX-[A-Za-z0-9_-]{12,}|AIza[0-9A-Za-z_-]{30,}|gh[pousr]_[A-Za-z0-9]{20,}|glpat-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|sk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,})\b/' => self::REDACTED,
            '/([?&](?:token|access_token|api_key|apikey|secret|password|sentry_key|sig)=)([^&#\s]+)/i' => '$1' . self::REDACTED,
            '/(\b[a-z][a-z0-9+.-]*:\/\/[^:@\/\s]{1,64}:)([^@\/\s]{1,256})(@)/i' => '$1' . self::REDACTED . '$3',
        ];
        foreach ($patterns as $rx => $rep) {
            $res = preg_replace($rx, $rep, $val);
            if ($res !== null) {
                $val = $res;
            }
        }
        return $val;
    }

    /** @param mixed $val @return mixed */
    private static function scrubValue(mixed $val, int $depth = 0): mixed
    {
        if ($depth >= 6 || $val === null || is_bool($val) || is_int($val) || is_float($val)) {
            return $val;
        }
        if (is_string($val)) {
            return self::scrubString($val);
        }
        if (is_array($val)) {
            $out = [];
            foreach ($val as $k => $v) {
                $kl = strtolower(str_replace('-', '_', (string)$k));
                $isSensitive = false;
                foreach (self::SENSITIVE_KEYS as $tok) {
                    if (str_contains($kl, str_replace('-', '_', $tok))) {
                        $isSensitive = true;
                        break;
                    }
                }
                $out[$k] = $isSensitive ? self::REDACTED : self::scrubValue($v, $depth + 1);
            }
            return $out;
        }
        return self::scrubString((string)$val);
    }

    /** @return array<string, mixed>|null */
    private static function buildRequestContext(): ?array
    {
        if (PHP_SAPI === 'cli' || empty($_SERVER['REQUEST_URI'])) {
            return null;
        }
        $scheme = (!empty($_SERVER['HTTPS']) && $_SERVER['HTTPS'] !== 'off') ? 'https' : 'http';
        $host = (string)($_SERVER['HTTP_HOST'] ?? 'localhost');
        return [
            'method' => (string)($_SERVER['REQUEST_METHOD'] ?? 'GET'),
            'url' => self::scrubString($scheme . '://' . $host . (string)$_SERVER['REQUEST_URI']),
        ];
    }

    /** @param array<string, mixed> $payload */
    private static function send(array $payload): void
    {
        try {
            $safe = self::scrubValue($payload);
            $json = json_encode($safe, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
            if ($json === false) {
                return;
            }
            $attempts = 1 + self::$maxRetries;
            for ($attempt = 1; $attempt <= $attempts; $attempt++) {
                $statusCode = self::postOnce($json);
                if ($statusCode >= 200 && $statusCode < 300) {
                    return;
                }
                $retryable = ($statusCode === 0 || $statusCode === 429 || $statusCode >= 500);
                if (!$retryable || $attempt >= $attempts) {
                    return;
                }
                usleep(150_000 * $attempt);
            }
        } catch (Throwable) {
            // Fail-safe: never break host PHP app
        }
    }

    private static function postOnce(string $json): int
    {
        if (function_exists('curl_init')) {
            $ch = curl_init(self::$ingestUrl);
            if ($ch === false) {
                return 0;
            }
            curl_setopt_array($ch, [
                CURLOPT_POST => true,
                CURLOPT_POSTFIELDS => $json,
                CURLOPT_RETURNTRANSFER => true,
                CURLOPT_FOLLOWLOCATION => false,
                CURLOPT_SSL_VERIFYPEER => true,
                CURLOPT_SSL_VERIFYHOST => 2,
                CURLOPT_TIMEOUT_MS => (int)(self::$timeout * 1000),
                CURLOPT_CONNECTTIMEOUT_MS => 1500,
                CURLOPT_HTTPHEADER => [
                    'Content-Type: application/json',
                    'X-API-Key: ' . self::$apiKey,
                    'User-Agent: ' . self::SDK_USER_AGENT,
                ],
            ]);
            $res = @curl_exec($ch);
            $code = ($res === false) ? 0 : (int)curl_getinfo($ch, CURLINFO_HTTP_CODE);
            @curl_close($ch);
            return $code;
        }
        $ctx = stream_context_create([
            'http' => [
                'method' => 'POST',
                'header' => "Content-Type: application/json\r\nX-API-Key: " . self::$apiKey . "\r\nUser-Agent: " . self::SDK_USER_AGENT . "\r\n",
                'content' => $json,
                'timeout' => self::$timeout,
                'follow_location' => 0,
                'ignore_errors' => true,
            ],
            'ssl' => [
                'verify_peer' => true,
                'verify_peer_name' => true,
            ],
        ]);
        $res = @file_get_contents(self::$ingestUrl, false, $ctx);
        if ($res === false) {
            return 0;
        }
        if (isset($http_response_header[0]) && preg_match('/\s(\d{3})\s/', $http_response_header[0], $m)) {
            return (int)$m[1];
        }
        return 202;
    }

    private static function uuid4(): string
    {
        $bytes = random_bytes(16);
        $bytes[6] = chr((ord($bytes[6]) & 0x0f) | 0x40);
        $bytes[8] = chr((ord($bytes[8]) & 0x3f) | 0x80);
        return vsprintf('%s%s-%s-%s-%s-%s%s%s', str_split(bin2hex($bytes), 4));
    }
}
