import { useState } from 'react';
import errorMessage from '../functions/errorMessage';

type ToggleConfigProps = {
  name: string;
  value: boolean;
  text?: string;
  updateCallback: (name: string, value: boolean) => void | Promise<void>;
  resetCallback?: (arg0: boolean) => void;
  onValue?: boolean | string;
  offValue?: boolean | string;
};

const ToggleConfig = ({
  name,
  value,
  text,
  updateCallback,
  resetCallback = undefined,
}: ToggleConfigProps) => {
  const [pending, setPending] = useState(false);
  const [failure, setFailure] = useState<string>();

  // The switch itself is the success signal -- it is drawn from the stored value, so a
  // switch that stays put already says the archive did not take the change. What it
  // cannot say is why, so a rejected write leaves the reason next to it instead of
  // rejecting into the console.
  const handleChange = async (checked: boolean) => {
    setPending(true);
    setFailure(undefined);

    try {
      await updateCallback(name, checked);
    } catch (error) {
      setFailure(errorMessage(error));
    } finally {
      setPending(false);
    }
  };

  return (
    <div className="toggle">
      {text && <p>{text}</p>}
      <div className="toggleBox">
        <input
          name={name}
          type="checkbox"
          checked={value}
          disabled={pending}
          onChange={event => {
            handleChange(event.target.checked);
          }}
        />

        {!value && (
          <label htmlFor="" className="ofbtn">
            Off
          </label>
        )}

        {value && (
          <label htmlFor="" className="onbtn">
            On
          </label>
        )}
      </div>

      {failure && (
        <span className="settings-error" role="alert">
          Not saved: {failure}
        </span>
      )}

      {resetCallback !== undefined && <button onClick={() => resetCallback(false)}>Reset</button>}
    </div>
  );
};

export default ToggleConfig;
