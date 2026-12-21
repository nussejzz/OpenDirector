import { useEffect, useRef, useState } from "react";
import { errorMessage } from "../../backend/api.ts";
import {
  H3_PARTITIONS,
  H3_PROFILES,
  H3_SAMPLERS,
  H3_TASKS,
  applyPrefill,
  fastH3Weights,
  h3WeightsDraft,
  h3WeightsFromDraft,
  partitionTasks,
  presetKey,
  profileDraft,
  warningKey,
  type H3WeightPreset,
  type H3WeightsDraft,
} from "../../backend/h3Weights.ts";
import { readH3WeightPreset, type ModelConfigInput } from "../../backend/models.ts";
import type { VideoAdapter } from "../../backend/rules.ts";
import type { VideoWeights } from "../../contracts/generated.ts";
import { useT } from "../../i18n/I18nProvider.tsx";

export function H3WeightsEditor({
  connection,
  modelId,
  adapter,
  value,
  onChange,
  onValidity,
}: {
  connection: ModelConfigInput;
  modelId: string;
  adapter: VideoAdapter;
  value: VideoWeights | null | undefined;
  onChange: (weights: VideoWeights | null) => void;
  onValidity: (error: string) => void;
}) {
  const t = useT();
  const [draft, setDraft] = useState(() => h3WeightsDraft(value));
  const [preset, setPreset] = useState<H3WeightPreset | null>(null);
  const [error, setError] = useState("");
  const [filling, setFilling] = useState(false);
  const emitted = useRef(JSON.stringify(value ?? null));
  const profile = useRef<string | null>(null);
  const emit = (weights: VideoWeights | null) => {
    emitted.current = JSON.stringify(weights);
    onChange(weights);
  };
  useEffect(() => {
    const next = JSON.stringify(value ?? null);
    if (next === emitted.current) return;
    emitted.current = next;
    setDraft(h3WeightsDraft(value));
    setError("");
  }, [value]);
  const read = (weights: VideoWeights | null) =>
    readH3WeightPreset({ ...connection, modelId, videoAdapter: adapter, videoWeights: weights });
  const request = JSON.stringify([connection.protocol, connection.connectionType, modelId, adapter, value ?? null]);
  useEffect(() => {
    let active = true;
    const timer = setTimeout(() => {
      void read(value ?? null)
        .then((result) => {
          if (!active) return;
          setPreset(result);
          const next = profileDraft(profile.current, result.profile, value);
          profile.current = result.profile;
          if (value && JSON.stringify(next.weights) !== JSON.stringify(value)) emit(next.weights);
          if (next.draft) {
            setDraft(next.draft);
            setError("");
          }
        })
        .catch(() => active && setPreset(null));
    }, 250);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [request]);
  const shown = Boolean(preset && H3_PROFILES.has(preset.profile));
  useEffect(() => {
    onValidity(shown ? error : "");
  }, [shown, error]);
  if (!preset || !shown) return null;
  const fast = preset.profile === "fasth3-omni";
  const failed = (failure: unknown) => setError(errorMessage(failure));
  const update = (next: H3WeightsDraft) => {
    setDraft(next);
    try {
      const weights = h3WeightsFromDraft(next);
      emit(fast ? fastH3Weights(weights) : weights);
      setError("");
    } catch (failure) {
      failed(failure);
    }
  };
  const patch = (changes: Partial<H3WeightsDraft>) => update({ ...draft, ...changes });
  const lora = (index: number, changes: Partial<H3WeightsDraft["lora"][number]>) =>
    patch({ lora: draft.lora.map((item, row) => (row === index ? { ...item, ...changes } : item)) });
  const fill = async () => {
    setFilling(true);
    try {
      const current = await read(h3WeightsFromDraft(draft));
      setPreset(current);
      update(applyPrefill(draft, current.prefill));
    } catch (failure) {
      failed(failure);
    } finally {
      setFilling(false);
    }
  };
  const number = (key: "steps" | "flowShift" | "audioFlowShift", label: string) => (
    <label className="cw-domain-field">
      {label}
      <input
        inputMode="decimal"
        value={draft[key]}
        placeholder={t("models.weights.serverDefault")}
        onChange={(event) => patch({ [key]: event.target.value })}
      />
    </label>
  );
  return (
    <details className="cw-h3-weights" open={value ? true : undefined}>
      <summary>{t("models.weights.heading")}</summary>
      <p className="cw-capability-help">{t(fast ? "models.weights.fastHelp" : "models.weights.help")}</p>
      {!fast && (
        <>
          <label className="cw-domain-field">
            {t("models.weights.partition")}
            <select
              value={draft.partition}
              onChange={(event) => patch({ partition: event.target.value as H3WeightsDraft["partition"] })}
            >
              <option value="">{t("models.weights.partitionUnset")}</option>
              {H3_PARTITIONS.map((partition) => (
                <option key={partition} value={partition}>
                  {t(`models.weights.partition.${partition}` as const)}
                </option>
              ))}
            </select>
          </label>
          <fieldset className="cw-h3-weights-tasks">
            <legend>{t("models.weights.tasks")}</legend>
            {H3_TASKS.map((task) => (
              <label key={task} className="cw-domain-checkbox">
                <input
                  type="checkbox"
                  checked={draft.tasks.includes(task)}
                  disabled={!draft.tasks.includes(task) && !partitionTasks(draft.partition).includes(task)}
                  onChange={(event) =>
                    patch({
                      tasks: event.target.checked
                        ? [...draft.tasks, task]
                        : draft.tasks.filter((item) => item !== task),
                    })
                  }
                />
                {t(`models.weights.task.${task}` as const)}
              </label>
            ))}
          </fieldset>
        </>
      )}
      {draft.lora.map((item, index) => (
        <div key={index} className="cw-h3-weights-lora">
          <label className="cw-domain-field">
            {t("models.weights.loraName")}
            <input value={item.name} onChange={(event) => lora(index, { name: event.target.value })} />
          </label>
          <label className="cw-domain-field">
            {t("models.weights.loraPath")}
            <input
              value={item.path}
              placeholder="/models/pika_h3_flex_turbo_4step_ref2va.safetensors"
              onChange={(event) => lora(index, { path: event.target.value })}
            />
          </label>
          <label className="cw-domain-field">
            {t("models.weights.loraScale")}
            <input inputMode="decimal" value={item.scale} onChange={(event) => lora(index, { scale: event.target.value })} />
          </label>
          <button
            type="button"
            className="cw-settings-button"
            aria-label={t("models.weights.removeLora", { index: index + 1 })}
            onClick={() => patch({ lora: draft.lora.filter((_, row) => row !== index) })}
          >
            {t("models.weights.remove")}
          </button>
        </div>
      ))}
      <div className="cw-capability-actions">
        {!draft.lora.length && (
          <button
            type="button"
            className="cw-settings-button"
            onClick={() => patch({ lora: [{ name: "", path: "", scale: "1" }] })}
          >
            {t("models.weights.addLora")}
          </button>
        )}
        {!fast && (
          <button type="button" className="cw-settings-button" disabled={filling} onClick={() => void fill()}>
            {t("models.weights.fill")}
          </button>
        )}
      </div>
      {!fast && (
        <>
          <label className="cw-domain-checkbox">
            <input type="checkbox" checked={draft.merged} onChange={(event) => patch({ merged: event.target.checked })} />
            {t("models.weights.merged")}
          </label>
          {number("steps", t("models.weights.steps"))}
          {number("flowShift", t("models.weights.flowShift"))}
          {number("audioFlowShift", t("models.weights.audioFlowShift"))}
          <label className="cw-domain-field">
            {t("models.weights.sampler")}
            <select
              value={draft.sampler}
              onChange={(event) => patch({ sampler: event.target.value as H3WeightsDraft["sampler"] })}
            >
              <option value="">{t("models.weights.serverDefault")}</option>
              {H3_SAMPLERS.map((sampler) => (
                <option key={sampler} value={sampler}>
                  {sampler}
                </option>
              ))}
            </select>
          </label>
          {preset.preset && (
            <p className="cw-model-note">
              {t("models.weights.detected", { name: t(presetKey(preset.preset)) })}
            </p>
          )}
        </>
      )}
      {preset.warnings.length > 0 && (
        <ul className="cw-h3-weights-warnings" aria-label={t("models.weights.warnings")}>
          {preset.warnings.map((code) => (
            <li key={code}>{t(warningKey(code))}</li>
          ))}
        </ul>
      )}
      {error && (
        <p role="alert" className="cw-model-feedback">
          {error}
        </p>
      )}
    </details>
  );
}
