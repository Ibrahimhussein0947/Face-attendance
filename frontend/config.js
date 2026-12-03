// The address of the backend API. Local testing uses the local server; the deployed site uses Fly.io.
window.APP_CONFIG = {
  API_URL: ["localhost", "127.0.0.1"].includes(location.hostname)
    ? "http://localhost:8000"
    : "https://face-attendance-k7q2m.fly.dev",
};
