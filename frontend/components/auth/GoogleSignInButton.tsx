'use client';

import React, { useCallback, useEffect, useRef, useState } from 'react';
import Script from 'next/script';
import { Loader2 } from 'lucide-react';
import { authApi } from '@/lib/api';

interface GoogleCredentialResponse {
  credential?: string;
}

interface GoogleButtonOptions {
  type: 'standard';
  theme: 'filled_black';
  size: 'large';
  text: 'continue_with';
  shape: 'rectangular';
  width: number;
  locale: 'vi';
}

declare global {
  interface Window {
    google?: {
      accounts: {
        id: {
          initialize: (options: {
            client_id: string;
            callback: (response: GoogleCredentialResponse) => void;
          }) => void;
          renderButton: (parent: HTMLElement, options: GoogleButtonOptions) => void;
        };
      };
    };
  }
}

interface GoogleSignInButtonProps {
  onSuccess: (credential: string) => Promise<void>;
}

const BUILD_GOOGLE_CLIENT_ID = (process.env.NEXT_PUBLIC_GOOGLE_CLIENT_ID ?? '').trim();

export function GoogleSignInButton({ onSuccess }: GoogleSignInButtonProps) {
  const buttonContainer = useRef<HTMLDivElement>(null);
  const onSuccessRef = useRef(onSuccess);
  const renderedForClientId = useRef<string | null>(null);
  const [clientId, setClientId] = useState<string>(BUILD_GOOGLE_CLIENT_ID);
  const [configChecked, setConfigChecked] = useState<boolean>(Boolean(BUILD_GOOGLE_CLIENT_ID));
  const [scriptReady, setScriptReady] = useState<boolean>(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    onSuccessRef.current = onSuccess;
  }, [onSuccess]);

  useEffect(() => {
    if (typeof window !== 'undefined' && window.google?.accounts?.id) {
      setScriptReady(true);
    }
  }, []);

  useEffect(() => {
    if (clientId) {
      setConfigChecked(true);
      return;
    }
    let active = true;
    authApi
      .config()
      .then((cfg) => {
        if (!active) return;
        if (cfg.google_client_id) {
          setClientId(cfg.google_client_id.trim());
        }
      })
      .catch(() => {
        // Ignore config fetch failure; fallback message will be shown
      })
      .finally(() => {
        if (active) setConfigChecked(true);
      });
    return () => {
      active = false;
    };
  }, [clientId]);

  const initializeButton = useCallback(() => {
    const google = typeof window !== 'undefined' ? window.google : undefined;
    const container = buttonContainer.current;
    if (!clientId || !google?.accounts?.id || !container) return;
    if (renderedForClientId.current === clientId && container.childElementCount > 0) return;

    google.accounts.id.initialize({
      client_id: clientId,
      callback: async ({ credential }) => {
        if (!credential) {
          setError('Google không trả về thông tin đăng nhập. Vui lòng thử lại.');
          return;
        }
        setError(null);
        setSubmitting(true);
        try {
          await onSuccessRef.current(credential);
        } catch (cause: unknown) {
          const apiError = cause as { displayMessage?: string; response?: { data?: { detail?: string } } };
          setError(apiError.displayMessage || apiError.response?.data?.detail || 'Không thể đăng nhập bằng Google');
        } finally {
          setSubmitting(false);
        }
      },
    });
    const measuredWidth = Math.floor(container.getBoundingClientRect().width) || 320;
    const clampedWidth = Math.min(400, Math.max(200, measuredWidth));
    container.innerHTML = '';
    google.accounts.id.renderButton(container, {
      type: 'standard',
      theme: 'filled_black',
      size: 'large',
      text: 'continue_with',
      shape: 'rectangular',
      width: clampedWidth,
      locale: 'vi',
    });
    renderedForClientId.current = clientId;
  }, [clientId]);

  useEffect(() => {
    if (scriptReady && clientId) {
      initializeButton();
    }
  }, [scriptReady, clientId, initializeButton]);

  if (!clientId && configChecked) {
    return <p className="text-center text-xs text-slate-500">Đăng nhập Google chưa được cấu hình trên hệ thống này.</p>;
  }

  return (
    <div>
      <Script
        src="https://accounts.google.com/gsi/client"
        strategy="afterInteractive"
        onReady={() => {
          setScriptReady(true);
          initializeButton();
        }}
        onError={() => setError('Không tải được dịch vụ đăng nhập Google. Vui lòng thử lại.')}
      />
      <div className={`relative flex min-h-10 justify-center ${submitting ? 'pointer-events-none opacity-60' : ''}`}>
        <div ref={buttonContainer} className="flex min-h-10 w-full justify-center" />
        {submitting && (
          <span className="absolute inset-0 flex items-center justify-center" aria-label="Đang đăng nhập">
            <Loader2 size={18} className="animate-spin text-brand-300" />
          </span>
        )}
      </div>
      {error && <p role="alert" className="mt-2 text-center text-sm text-red-300">{error}</p>}
    </div>
  );
}
