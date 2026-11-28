import { useEffect, useRef, useState } from 'react';
import LoadingIndicator from './LoadingIndicator';
import errorMessage from '../functions/errorMessage';

type SaveStatus = 'idle' | 'pending' | 'success' | 'failed';

type InputTextProps = {
  type: 'text' | 'number';
  name: string;
  value: string | number | null;
  setValue:
    | React.Dispatch<React.SetStateAction<string | null>>
    | React.Dispatch<React.SetStateAction<number | null>>;
  oldValue: string | number | null;
  updateCallback: (arg0: string, arg1: string | boolean | number | null) => void | Promise<void>;
};

const InputConfig = ({ type, name, value, setValue, oldValue, updateCallback }: InputTextProps) => {
  const [status, setStatus] = useState<SaveStatus>('idle');
  const [failure, setFailure] = useState<string>();
  const clearTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (clearTimer.current) {
        clearTimeout(clearTimer.current);
      }
    };
  }, []);

  const handleChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (type === 'number') {
      const inputValue = e.target.value;

      if (inputValue === '') {
        setValue(null);
      } else {
        const numericValue = Number(inputValue);
        (setValue as React.Dispatch<React.SetStateAction<number | null>>)(numericValue);
      }
    } else {
      (setValue as React.Dispatch<React.SetStateAction<string | null>>)(e.target.value);
    }
  };

  // Saved means the archive said so. The callback is awaited, so the tick cannot appear
  // before the request has even left the browser, and a rejection becomes visible text
  // instead of a tick that lies.
  const handleUpdate = async (name: string, value: string | boolean | number | null) => {
    if (clearTimer.current) {
      clearTimeout(clearTimer.current);
    }

    setStatus('pending');
    setFailure(undefined);

    try {
      await updateCallback(name, value);
      setStatus('success');
      clearTimer.current = setTimeout(() => setStatus('idle'), 3000);
    } catch (error) {
      setStatus('failed');
      setFailure(errorMessage(error));
    }
  };

  return (
    <div>
      <input type={type} name={name} value={value ?? ''} onChange={handleChange} />
      <div className="button-box">
        {value !== null && value !== oldValue && (
          <>
            <button onClick={() => handleUpdate(name, value)}>Update</button>
            {/* eslint-disable-next-line @typescript-eslint/no-explicit-any */}
            <button onClick={() => setValue(oldValue as any)}>Cancel</button>
          </>
        )}
        {oldValue !== null && <button onClick={() => handleUpdate(name, null)}>reset</button>}
        {status === 'pending' && <LoadingIndicator />}
        {status === 'success' && <span className="settings-saved">✅</span>}
        {status === 'failed' && (
          <span className="settings-error" role="alert">
            Not saved: {failure}
          </span>
        )}
      </div>
    </div>
  );
};

export default InputConfig;
