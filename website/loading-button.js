/* Reusable async-action button for Hunter Domain. Animation mechanics follow the supplied component. */
class LoadingButton extends HTMLElement {
  static get observedAttributes() { return ['loading', 'disabled', 'type', 'aria-label', 'title']; }

  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this.shadowRoot.innerHTML = `
      <style>
        :host { display: inline-block; vertical-align: middle; min-width: 0; box-sizing: border-box; min-height: 0 !important; height: auto !important; margin: 0; padding: 0 !important; border: 0 !important; border-radius: 0 !important; background: transparent !important; color: inherit; box-shadow: none !important; }
        *, *::before, *::after { box-sizing: border-box; }
        button {
          position: relative; display: flex; align-items: center; justify-content: center;
          width: 100%; min-width: 0; min-height: var(--lb-height, 42px);
          height: var(--lb-height, 42px); padding: var(--lb-padding, 8px 12px);
          appearance: none; -webkit-appearance: none; outline: 0; box-shadow: none;
          border: var(--lb-border, 1px solid var(--line, #2a2a2a));
          border-radius: var(--lb-radius, 6px); background: var(--lb-bg, #0b0b0b) !important;
          color: var(--lb-fg, #ededed) !important; font: var(--lb-font, inherit);
          cursor: pointer; overflow: hidden; transition: transform .1s ease, opacity .2s ease, background-color .16s ease;
          -webkit-tap-highlight-color: transparent;
        }
        button:active:not(.loading):not(:disabled) { transform: scale(.97); }
        button:disabled { opacity: .55; cursor: not-allowed; }
        button:focus { outline: 0; box-shadow: none; }
        button:focus-visible { outline: 1px solid var(--lb-focus-color, var(--line, #555)); outline-offset: 2px; }
        .label { display: inline-flex; align-items: center; gap: 12px; white-space: nowrap; transition: opacity .2s ease, transform .25s ease; }
        .loader {
          position: absolute; top: 50%; left: 50%; width: 28px; height: 28px;
          margin: -14px 0 0 -14px; opacity: 0; transform: scale(.2) rotate(-90deg);
          transition: opacity .2s ease, transform .45s cubic-bezier(.34,1.56,.64,1);
        }
        .loader::before, .loader::after {
          content: ""; position: absolute; border-radius: 50%;
          -webkit-mask: radial-gradient(farthest-side, transparent calc(100% - 3px), #000 calc(100% - 2.5px));
                  mask: radial-gradient(farthest-side, transparent calc(100% - 3px), #000 calc(100% - 2.5px));
        }
        .loader::before { inset: 0; background: conic-gradient(from 0deg, transparent 0%, color-mix(in srgb, var(--lb-loader-color, #ededed) 18%, transparent) 40%, var(--lb-loader-color, #ededed) 100%); }
        .loader::after { inset: 6px; background: conic-gradient(from 0deg, transparent 0%, color-mix(in srgb, var(--lb-loader-color, #ededed) 15%, transparent) 50%, color-mix(in srgb, var(--lb-loader-color, #ededed) 85%, transparent) 100%); }
        .dot { position: absolute; top: 50%; left: 50%; width: 6px; height: 6px; margin: -3px 0 0 -3px; border-radius: 50%; background: var(--lb-dot-color, var(--lb-loader-color, #ededed)); }
        button.loading { cursor: default; pointer-events: none; box-shadow: none; }
        button.loading .label { opacity: 0; transform: scale(.5) translateY(-6px); }
        button.loading .loader { opacity: 1; transform: scale(1) rotate(0deg); }
        button.loading .loader::before { animation: spin 1s cubic-bezier(.5,.1,.5,.9) infinite; }
        button.loading .loader::after { animation: spin-rev .7s linear infinite; }
        button.loading .dot { animation: pulse 1s ease-in-out infinite; }
        @keyframes spin { to { transform: rotate(360deg); } }
        @keyframes spin-rev { to { transform: rotate(-360deg); } }
        @keyframes pulse { 0%,100% { transform: scale(.6); opacity: .6; } 50% { transform: scale(1.3); opacity: 1; } }
        @media (prefers-reduced-motion: reduce) {
          button, .label, .loader { transition: none; }
          button.loading .loader::before, button.loading .loader::after, button.loading .dot { animation-duration: 2s; }
        }
      </style>
      <button part="button" type="button">
        <span class="label"><slot></slot></span>
        <span class="loader" aria-hidden="true"><span class="dot"></span></span>
      </button>`;
    this._btn = this.shadowRoot.querySelector('button');
    this._btn.addEventListener('click', (event) => {
      if (this.disabled || this.loading) {
        event.preventDefault();
        return;
      }
      if (this.getAttribute('type') === 'submit') {
        const form = this.closest('form');
        if (form) {
          // The composed click reaches listeners on this custom element first.
          // Submit after those listeners have had a chance to prevent the action.
          Promise.resolve().then(() => {
            if (!event.defaultPrevented && !this.disabled && !this.loading && form.isConnected) {
              if (typeof form.requestSubmit === 'function') form.requestSubmit();
              else form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
            }
          });
        }
      }
    });
  }

  connectedCallback() {
    this._syncAttributes();
    this._ensureNativeSubmitter();
  }

  attributeChangedCallback() {
    this._syncAttributes();
    if (this.isConnected) this._ensureNativeSubmitter();
  }

  _ensureNativeSubmitter() {
    if (this.getAttribute('type') !== 'submit' || this._nativeSubmitter) return;
    const form = this.closest('form');
    if (!form) return;
    const submitter = document.createElement('button');
    submitter.type = 'submit';
    submitter.tabIndex = -1;
    submitter.setAttribute('aria-hidden', 'true');
    submitter.dataset.loadingButtonSubmitter = 'true';
    submitter.style.cssText = 'position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0;';
    form.appendChild(submitter);
    this._nativeSubmitter = submitter;
  }

  _syncAttributes() {
    if (!this._btn) return;
    this._btn.classList.toggle('loading', this.loading);
    this._btn.disabled = this.disabled || this.loading;
    const label = this.getAttribute('aria-label');
    if (label) this._btn.setAttribute('aria-label', label);
    else this._btn.removeAttribute('aria-label');
    const title = this.getAttribute('title');
    if (title) this._btn.title = title;
    else this._btn.removeAttribute('title');
  }

  get loading() { return this.hasAttribute('loading'); }
  set loading(value) { value ? this.setAttribute('loading', '') : this.removeAttribute('loading'); }
  get disabled() { return this.hasAttribute('disabled'); }
  set disabled(value) { value ? this.setAttribute('disabled', '') : this.removeAttribute('disabled'); }
  get type() { return this.getAttribute('type') || 'button'; }
  set type(value) { this.setAttribute('type', value === 'submit' ? 'submit' : 'button'); }
  focus(options) { this._btn.focus(options); }
}

if (!customElements.get('loading-button')) customElements.define('loading-button', LoadingButton);
