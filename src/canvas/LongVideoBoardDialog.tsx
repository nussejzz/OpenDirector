import { useEffect, useRef, useState } from "react";
import { errorMessage } from "../backend/api";
import { isGenerationModel, modelLabel, type ModelConfig } from "../backend/rules.ts";
import type { LongVideoBoardCreateInput } from "../contracts/generated.ts";
import { RULE_FACTS } from "../contracts/ruleFacts.generated.ts";
import { useI18n } from "../i18n/I18nProvider";
import { CanvasIcon } from "./CanvasIcon";
import {
  boardRatios,
  boardRowLimit,
  boardSeconds,
  boardVideoModels,
  defaultWorkflow,
  parseSeed,
  type BoardWorkflow,
} from "./longVideoBoard.ts";
import type { CanvasNode } from "./model";
import "./long-video-board.css";

type Ratio = LongVideoBoardCreateInput["aspectRatio"] & string;
interface Row {
  key: string;
  videoPrompt: string;
  imagePrompt: string;
}

const row = (): Row => ({ key: crypto.randomUUID(), videoPrompt: "", imagePrompt: "" });

/** Lays out a new long-video board: one row per hop, its final node referencing the selected clips.
 * The workflow picks the video model: full reference (storyboard images and clips) or text only. */
export function LongVideoBoardDialog({
  models,
  references,
  onClose,
  onSubmit,
}: {
  models: readonly ModelConfig[];
  references: readonly CanvasNode[];
  onClose: () => void;
  onSubmit: (payload: LongVideoBoardCreateInput) => Promise<void>;
}) {
  const { t, locale } = useI18n();
  const dialog = useRef<HTMLDialogElement>(null);
  const [workflow, setWorkflow] = useState<BoardWorkflow>(() => defaultWorkflow(models, references.length > 0));
  const textOnly = workflow === "t2va";
  const videoModels = boardVideoModels(models, workflow);
  const imageModels = models.filter((model) => model.kind === "image" && isGenerationModel(model));
  const [title, setTitle] = useState(() => t("canvas.workspace.longVideoBoard.defaultName"));
  const [videoModel, setVideoModel] = useState(videoModels[0]?.id ?? "");
  const [imageModel, setImageModel] = useState("");
  const [ratio, setRatio] = useState<Ratio>(RULE_FACTS.h3LongVideoRatios[0]);
  const [seedText, setSeedText] = useState("");
  const [character, setCharacter] = useState("");
  const [rows, setRows] = useState<Row[]>(() => [row()]);
  const ratios = boardRatios(videoModels.find((model) => model.id === videoModel));
  const seed = parseSeed(seedText);
  const chooseWorkflow = (next: BoardWorkflow) => {
    const candidates = boardVideoModels(models, next);
    const allowed = boardRatios(candidates[0]);
    setWorkflow(next);
    setVideoModel(candidates[0]?.id ?? "");
    if (!allowed.includes(ratio)) setRatio(allowed[0] ?? RULE_FACTS.h3LongVideoRatios[0]);
  };
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    const element = dialog.current!;
    element.showModal();
    return () => element.close();
  }, []);
  // A text-only board sends no references; its hops have the image-only lengths.
  const used = textOnly ? [] : references;
  const videos = used.filter((node) => node.type === "video");
  const audios = used.filter((node) => node.type === "audio");
  const hasVideo = videos.length > 0;
  const limit = boardRowLimit(hasVideo);
  const tooManyReferences = videos.length > 1 || audios.length > 3;
  const needsImageModel = !textOnly && Boolean(character.trim() || rows.some((value) => value.imagePrompt.trim()));
  const names = references.map((node) => node.data.title).join(t("canvas.workspace.longVideoBoard.separator"));
  const issue = !videoModels.length
    ? t(textOnly ? "canvas.workspace.longVideoBoard.noT2vaModel" : "canvas.workspace.longVideoBoard.noVideoModel")
    : tooManyReferences
      ? t("canvas.workspace.longVideoBoard.referencesTooMany")
      : rows.length > limit
        ? t("canvas.workspace.longVideoBoard.limit", { limit })
        : needsImageModel && !imageModel
          ? t("canvas.workspace.longVideoBoard.imageModelRequired")
          : seed === null
            ? t("canvas.workspace.longVideoBoard.seedInvalid", { max: RULE_FACTS.h3LongVideoSeedLimit - 1 })
            : "";
  const ready = !issue && Boolean(title.trim() && videoModel) && rows.every((value) => value.videoPrompt.trim());
  const update = (key: string, patch: Partial<Row>) =>
    setRows((current) => current.map((value) => (value.key === key ? { ...value, ...patch } : value)));
  const cancel = () => {
    if (!busy) onClose();
  };
  return (
    <dialog
      ref={dialog}
      className="cw-project-dialog cw-long-video-dialog"
      aria-labelledby="long-video-board-dialog-title"
      onCancel={(event) => {
        event.preventDefault();
        cancel();
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget) cancel();
      }}
    >
      <form
        onSubmit={async (event) => {
          event.preventDefault();
          if (busy || !ready) return;
          setBusy(true);
          setError("");
          try {
            await onSubmit({
              title: title.trim(),
              videoModelConfigId: videoModel,
              imageModelConfigId: needsImageModel ? imageModel : null,
              aspectRatio: ratio,
              characterPrompt: textOnly ? null : character.trim() || null,
              referenceItemIds: used.map((node) => node.id),
              ...(seed !== undefined && seed !== null ? { seed } : {}),
              rows: rows.map((value) => ({
                videoPrompt: value.videoPrompt.trim(),
                imagePrompt: textOnly ? null : value.imagePrompt.trim() || null,
              })),
              locale,
            });
            onClose();
          } catch (reason) {
            setError(errorMessage(reason));
            setBusy(false);
          }
        }}
      >
        <h2 id="long-video-board-dialog-title">{t("canvas.menu.newLongVideoBoard")}</h2>
        <fieldset className="cw-long-video-workflow" disabled={busy}>
          <legend>{t("canvas.workspace.longVideoBoard.workflow")}</legend>
          {(["ref2va", "t2va"] as const).map((value) => (
            <label key={value} className={workflow === value ? "cw-is-active" : undefined}>
              <input
                type="radio"
                name="long-video-board-workflow"
                value={value}
                checked={workflow === value}
                onChange={() => chooseWorkflow(value)}
              />
              <span>
                <strong>
                  {t(value === "t2va" ? "canvas.workspace.longVideoBoard.workflowT2va" : "canvas.workspace.longVideoBoard.workflowRef2va")}
                </strong>
                <small>
                  {t(value === "t2va"
                    ? "canvas.workspace.longVideoBoard.workflowT2vaHint"
                    : "canvas.workspace.longVideoBoard.workflowRef2vaHint")}
                </small>
              </span>
            </label>
          ))}
        </fieldset>
        <label htmlFor="long-video-board-title">{t("canvas.workspace.longVideoBoard.name")}</label>
        <input
          id="long-video-board-title"
          required
          maxLength={120}
          disabled={busy}
          value={title}
          onChange={(event) => setTitle(event.target.value)}
        />
        <div className="cw-long-video-dialog-grid">
          <div>
            <label htmlFor="long-video-board-video-model">{t("canvas.workspace.longVideoBoard.videoModel")}</label>
            <select id="long-video-board-video-model" value={videoModel} disabled={busy} onChange={(event) => setVideoModel(event.target.value)}>
              {videoModels.map((model) => (
                <option key={model.id} value={model.id}>{modelLabel(model)}</option>
              ))}
            </select>
          </div>
          {!textOnly && (
            <div>
              <label htmlFor="long-video-board-image-model">{t("canvas.workspace.longVideoBoard.imageModel")}</label>
              <select id="long-video-board-image-model" value={imageModel} disabled={busy} onChange={(event) => setImageModel(event.target.value)}>
                <option value="">{t("canvas.workspace.longVideoBoard.imageModelNone")}</option>
                {imageModels.map((model) => (
                  <option key={model.id} value={model.id}>{modelLabel(model)}</option>
                ))}
              </select>
            </div>
          )}
          <div>
            <label htmlFor="long-video-board-ratio">{t("canvas.workspace.longVideoBoard.ratio")}</label>
            <select id="long-video-board-ratio" value={ratio} disabled={busy} onChange={(event) => setRatio(event.target.value as Ratio)}>
              {ratios.map((value) => (
                <option key={value} value={value}>{value}</option>
              ))}
            </select>
          </div>
          <div>
            <label htmlFor="long-video-board-seed">{t("canvas.workspace.longVideoBoard.seed")}</label>
            <input
              id="long-video-board-seed"
              inputMode="numeric"
              autoComplete="off"
              disabled={busy}
              placeholder={t("canvas.workspace.longVideoBoard.seedPlaceholder")}
              value={seedText}
              onChange={(event) => setSeedText(event.target.value)}
            />
          </div>
        </div>
        <fieldset className="cw-long-video-dialog-rows" disabled={busy}>
          <legend>{t("canvas.workspace.longVideoBoard.rows")}</legend>
          {rows.map((value, index) => (
            <div className="cw-long-video-dialog-row" key={value.key}>
              <div className="cw-long-video-dialog-row-heading">
                <strong>{t("canvas.workspace.longVideoBoard.row", { n: index + 1 })}</strong>
                <button
                  type="button"
                  aria-label={t("canvas.workspace.longVideoBoard.removeRow", { n: index + 1 })}
                  disabled={rows.length === 1}
                  onClick={() => setRows((current) => current.filter((item) => item.key !== value.key))}
                >
                  <CanvasIcon name="trash" size={14} />
                </button>
              </div>
              <textarea
                aria-label={t("canvas.workspace.longVideoBoard.videoPromptRow", { n: index + 1 })}
                placeholder={t("canvas.workspace.longVideoBoard.videoPrompt")}
                rows={2}
                required
                value={value.videoPrompt}
                onChange={(event) => update(value.key, { videoPrompt: event.target.value })}
              />
              {!textOnly && (
                <input
                  aria-label={t("canvas.workspace.longVideoBoard.imagePromptRow", { n: index + 1 })}
                  placeholder={t("canvas.workspace.longVideoBoard.imagePrompt")}
                  value={value.imagePrompt}
                  onChange={(event) => update(value.key, { imagePrompt: event.target.value })}
                />
              )}
            </div>
          ))}
          <button
            type="button"
            className="cw-long-video-dialog-add"
            disabled={rows.length >= limit}
            onClick={() => setRows((current) => [...current, row()])}
          >
            <CanvasIcon name="plus" size={14} />
            {t("canvas.workspace.longVideoBoard.addRow")}
          </button>
        </fieldset>
        {!textOnly && (
          <>
            <label htmlFor="long-video-board-character">{t("canvas.workspace.longVideoBoard.character")}</label>
            <textarea
              id="long-video-board-character"
              rows={2}
              disabled={busy}
              value={character}
              onChange={(event) => setCharacter(event.target.value)}
            />
          </>
        )}
        {textOnly ? (
          references.length > 0 && <p>{t("canvas.workspace.longVideoBoard.referencesUnused", { names })}</p>
        ) : (
          <p>
            {references.length
              ? t("canvas.workspace.longVideoBoard.references", { names })
              : t("canvas.workspace.longVideoBoard.referencesNone")}
          </p>
        )}
        <p className="cw-long-video-dialog-total" role="status">
          {t("canvas.workspace.longVideoBoard.total", { seconds: boardSeconds(rows.length, hasVideo).toFixed(1) })}
          {" · "}
          {t("canvas.workspace.longVideoBoard.limit", { limit })}
        </p>
        {(error || issue) && (
          <p className="cw-project-error" role="alert">
            {error || issue}
          </p>
        )}
        <div className="cw-project-dialog-actions">
          <button type="button" disabled={busy} onClick={cancel}>
            {t("common.cancel")}
          </button>
          <button className="cw-light-button" disabled={busy || !ready} type="submit">
            {busy ? t("canvas.workspace.longVideoBoard.creating") : t("canvas.workspace.longVideoBoard.create")}
          </button>
        </div>
      </form>
    </dialog>
  );
}
