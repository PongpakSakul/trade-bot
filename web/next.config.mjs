export default {
  async rewrites() {
    return [
      {
        source: "/api/:name(scans|paper|stocks|portfolio|spot)",
        destination:
          (process.env.API_ORIGIN || "http://127.0.0.1:8011") + "/api/:name",
      },
    ];
  },
};
