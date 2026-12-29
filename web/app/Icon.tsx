const paths = {
  A: "M3 19V5m0 14h18M6 14l5-5 4 3 6-7m-5 0h5v5",
  B: "M9 4v16m4-16v3m0 10v3M6 7h8c5 0 5 5 0 5H9m5 0c6 0 6 5 0 5H6",
  C: "M6 5h15l-3 3H3zm-3 6h15l3 3H6zm3 6h15l-3 3H3z",
  D: "M11 3a9 9 0 1 0 10 10H11zm4 0v6h6a8 8 0 0 0-6-6z",
  refresh: "M20 11a8 8 0 1 0-2 7M20 4v7h-7",
  pulse: "M2 12h5l3-8 4 16 3-8h5",
  scanner: "M3 9V4h5m8 0h5v5m0 6v5h-5M8 20H3v-5m0-3h18",
  grid: "M3 3h7v7H3zm11 0h7v7h-7zM3 14h7v7H3zm11 0h7v7h-7z",
  shield: "M12 2l8 3v6q0 7-8 11-8-4-8-11V5zm-4 9 3 3 5-5",
  bag: "M3 7h18v13H3zm5 0V4h8v3M3 12q9 4 18 0m-9 0v3",
  list: "M4 6h16M4 12h16M4 18h16",
};
export default function Icon({ name }: { name: string }) {
  return (
    <svg
      width="18"
      height="18"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeLinecap="round"
      strokeLinejoin="round"
      strokeWidth="1.7"
      aria-hidden
    >
      <path d={paths[name]} />
    </svg>
  );
}
