import { useEffect, useState } from "react";
import { FaCheckCircle, FaClock, FaExclamationCircle, FaSpinner } from "react-icons/fa";

function Elapsed() {
  const [s, setS] = useState(0);
  useEffect(() => {
    const t = setInterval(() => setS((v) => v + 1), 1000);
    return () => clearInterval(t);
  }, []);
  return <span className="tabular-nums text-slate-500">{s}s</span>;
}

export default function AgentStatus({ agents }) {
  return (
    <div className="bg-white p-5 rounded-xl border border-slate-200 space-y-3">
      <h2 className="font-semibold text-slate-900">Agent Progress</h2>
      {agents.map((a) => (
        <div key={a.id} className="flex items-center justify-between p-3 transition-colors duration-300 rounded-lg bg-slate-50 border border-slate-200">
          <span className="text-sm font-medium text-slate-800">{a.name}</span>
          <span className="flex items-center gap-1.5 text-xs font-medium">
            {a.status === "running" && <><FaSpinner className="animate-spin text-indigo-600" /> Running <Elapsed /></>}
            {a.status === "done" && <><FaCheckCircle className="text-emerald-600" /> Done</>}
            {a.status === "error" && <><FaExclamationCircle className="text-red-600" /> Failed</>}
            {a.status === "pending" && <><FaClock className="text-slate-400" /> Waiting</>}
          </span>
        </div>
      ))}
    </div>
  );
}
