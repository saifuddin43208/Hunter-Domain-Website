/* Hunter Domain API configuration.
   Keep API calls same-origin so Vercel can apply website/vercel.json rewrites
   to the Wispbyte aiohttp service without browser mixed-content or CORS issues.
   The backend URL and all storage credentials remain server-side. */
window.HD_API_BASE = window.location.origin;
